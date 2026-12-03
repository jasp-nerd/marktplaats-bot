"""Asking a model about one listing, one wish or one offer, and checking what comes back.

The model's answer is validated and then held to three rules in code, because they are too
important to leave to sampling (research C found models break each of them now and then):

- any requirement the model itself marked unmet makes the verdict "skip";
- a likely scam is never an "alert";
- neither is a bait price, an asking price far below the model's own low estimate.

The fair price is the model's estimate, never a fact: the dashboard labels it as such.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from marktplaats_monitor.ai import prompts
from marktplaats_monitor.ai.config import AiConfig
from marktplaats_monitor.ai.providers import AiError, Answer, Prompt, Provider, make_provider
from marktplaats_monitor.log import get_logger
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail, SiteKey

log = get_logger(__name__)

Decision = Literal["alert", "maybe", "skip"]
PriceLabel = Literal["bargain", "good", "fair", "high", "unknown"]
CheckStatus = Literal["met", "unmet", "unknown"]

# An asking price under this share of the model's low estimate is a bait price: the classic
# "a third of the normal price from a new account" scam.
BAIT_SHARE = 0.4
MAX_REASONS = 3
MAX_RED_FLAGS = 4
# A reply that does not fit the schema happens in the json_object and prompt modes and from
# the CLIs, where nothing enforces the shape; a second sample usually fits.
ATTEMPTS = 2


class Requirement(BaseModel):
    """One hard requirement from the wish, and whether the listing meets it."""

    model_config = ConfigDict(frozen=True)

    text: str
    status: CheckStatus


class Verdict(BaseModel):
    """What the AI thinks of one listing for one wish."""

    model_config = ConfigDict(frozen=True)

    decision: Decision
    summary: str
    reasons: tuple[str, ...]
    requirements: tuple[Requirement, ...]
    fair_price_low_cents: int | None
    fair_price_high_cents: int | None
    price_label: PriceLabel
    red_flags: tuple[str, ...]
    ask_seller: str | None
    model: str
    cost_usd: float | None
    ms: int


class SearchPlan(BaseModel):
    """A search the AI suggests for a wish. The user confirms it in the form before saving.

    Categories are names; the caller maps them to Marktplaats ids with the taxonomy.
    """

    model_config = ConfigDict(frozen=True)

    query: str
    synonyms: tuple[str, ...]
    l1_category: str | None
    l2_category: str | None
    price_min_cents: int | None
    price_max_cents: int | None
    exclude_words: tuple[str, ...]
    requirements: tuple[str, ...]
    refined_wish: str
    model: str
    cost_usd: float | None
    ms: int


class _Check(BaseModel):
    # The schema's `evidence` is there to make the model look before it rules; we drop it.
    requirement: str
    status: CheckStatus


class _FairPrice(BaseModel):
    low: int
    high: int


class _RawVerdict(BaseModel):
    """The judging schema as the model fills it; lenient where a non-strict mode may skip."""

    checks: list[_Check] = []
    verdict: Decision
    summary: str
    reasons: list[str] = []
    fair_price_eur: _FairPrice | None = None
    price_verdict: PriceLabel = "unknown"
    red_flags: list[str] = []
    scam_risk: Literal["low", "medium", "high"] = "low"
    ask_seller: str = ""


class _RawPlan(BaseModel):
    query: str
    synonyms: list[str] = []
    l1_category: str | None = None
    l2_category: str | None = None
    price_min_eur: int | None = None
    price_max_eur: int | None = None
    exclude_words: list[str] = []
    requirements: list[str] = []
    refined_wish: str = ""


class _RawOffer(BaseModel):
    message: str


async def ask[Shape: BaseModel](
    provider: Provider, prompt: Prompt, shape: type[Shape]
) -> tuple[Shape, Answer, float | None]:
    """One answer in the given shape, and the cost of every attempt it took."""
    spent: float | None = None
    for attempt in range(ATTEMPTS):
        try:
            answer = await provider.complete(prompt)
        except AiError as exc:
            if exc.code != "bad_output" or attempt == ATTEMPTS - 1:
                raise
            log.info("ai.reply_unreadable", attempt=attempt + 1)
            continue
        if answer.cost_usd is not None:
            spent = (spent or 0.0) + answer.cost_usd
        try:
            return shape.model_validate(answer.content), answer, spent
        except ValidationError as exc:
            if attempt == ATTEMPTS - 1:
                raise AiError("bad_output", str(exc)[:200]) from exc
            log.info("ai.reply_off_schema", attempt=attempt + 1)
    raise AssertionError("unreachable: the last attempt always returns or raises")


def _cents(euros: int | None) -> int | None:
    return euros * 100 if euros is not None and euros > 0 else None


def _fair_range(raw: _RawVerdict) -> tuple[int | None, int | None]:
    if raw.fair_price_eur is None:
        return None, None
    low, high = sorted((raw.fair_price_eur.low, raw.fair_price_eur.high))
    if low <= 0:
        return None, None
    return low * 100, high * 100


def _clean(texts: Sequence[str], limit: int) -> tuple[str, ...]:
    return tuple(text.strip() for text in texts if text.strip())[:limit]


def decide(raw: _RawVerdict, price_cents: int | None) -> Decision:
    """The model's verdict, held to the rules the module docstring lists."""
    if any(check.status == "unmet" for check in raw.checks):
        return "skip"
    low, _ = _fair_range(raw)
    bait = bool(price_cents and low and price_cents < BAIT_SHARE * low)
    if raw.verdict == "alert" and (raw.scam_risk == "high" or bait):
        return "maybe"
    return raw.verdict


async def judge_with(
    provider: Provider,
    listing: Listing,
    detail: ListingDetail | None,
    wish: str,
    *,
    language: str,
    with_photos: bool,
) -> Verdict:
    """Judge one listing with a provider the caller keeps (the service does)."""
    prompt = Prompt(
        system=prompts.judge_system(listing.site, language),
        user=prompts.judge_user(listing, detail, wish),
        schema=prompts.JUDGE_SCHEMA,
        schema_name="listing_verdict",
        photo_urls=prompts.photos_of(listing, detail) if with_photos else (),
    )
    raw, answer, cost = await ask(provider, prompt, _RawVerdict)
    price = detail.price_cents if detail and detail.price_cents is not None else listing.price_cents
    low, high = _fair_range(raw)
    return Verdict(
        decision=decide(raw, price),
        summary=raw.summary.strip(),
        reasons=_clean(raw.reasons, MAX_REASONS),
        requirements=tuple(
            Requirement(text=check.requirement.strip(), status=check.status) for check in raw.checks
        ),
        fair_price_low_cents=low,
        fair_price_high_cents=high,
        price_label=raw.price_verdict,
        red_flags=_clean(raw.red_flags, MAX_RED_FLAGS),
        ask_seller=raw.ask_seller.strip() or None,
        model=answer.model,
        cost_usd=cost,
        ms=answer.ms,
    )


@contextlib.asynccontextmanager
async def _provider(cfg: AiConfig, http: httpx.AsyncClient | None) -> AsyncIterator[Provider]:
    """A provider on the caller's HTTP client, or on a short-lived one of our own."""
    if http is not None:
        yield make_provider(cfg, http)
        return
    async with httpx.AsyncClient() as own:
        yield make_provider(cfg, own)


async def judge(
    listing: Listing,
    detail: ListingDetail | None,
    wish: str,
    cfg: AiConfig,
    *,
    language: str,
    with_photos: bool,
    http: httpx.AsyncClient | None = None,
) -> Verdict:
    """Judge one listing against a wish. Raises AiError when no answer could be had."""
    async with _provider(cfg, http) as provider:
        return await judge_with(
            provider, listing, detail, wish, language=language, with_photos=with_photos
        )


async def plan_with(
    provider: Provider,
    wish: str,
    *,
    language: str,
    site: SiteKey,
    categories: Mapping[str, Sequence[str]] | None = None,
) -> SearchPlan:
    """Plan a search with a provider the caller keeps; see `plan_search`."""
    prompt = Prompt(
        system=prompts.plan_system(site, language, categories),
        user=f"Buyer's wish: {wish.strip()}",
        schema=prompts.PLAN_SCHEMA,
        schema_name="search_plan",
    )
    raw, answer, cost = await ask(provider, prompt, _RawPlan)
    low, high = _cents(raw.price_min_eur), _cents(raw.price_max_eur)
    if low is not None and high is not None and low > high:
        low, high = high, low
    return SearchPlan(
        query=raw.query.strip(),
        synonyms=_clean(raw.synonyms, 4),
        l1_category=raw.l1_category or None,
        l2_category=raw.l2_category or None,
        price_min_cents=low,
        price_max_cents=high,
        exclude_words=_clean(raw.exclude_words, 6),
        requirements=_clean(raw.requirements, 10),
        refined_wish=raw.refined_wish.strip() or wish.strip(),
        model=answer.model,
        cost_usd=cost,
        ms=answer.ms,
    )


async def plan_search(
    wish: str,
    cfg: AiConfig,
    *,
    language: str,
    site: SiteKey,
    categories: Mapping[str, Sequence[str]] | None = None,
    http: httpx.AsyncClient | None = None,
) -> SearchPlan:
    """Turn "describe what you want" into search words, filters and a sharper wish.

    `categories` maps main category names to their subcategory names; with it the model
    picks from real names instead of guessing them (it guessed "Sport en Fitness" for a
    racing bike without the list). Raises AiError.
    """
    async with _provider(cfg, http) as provider:
        return await plan_with(provider, wish, language=language, site=site, categories=categories)


async def offer_with(
    provider: Provider,
    listing: Listing,
    wish: str,
    *,
    language: str,
    detail: ListingDetail | None = None,
) -> tuple[str, float | None]:
    """Draft an offer with a provider the caller keeps: the message and what it cost."""
    prompt = Prompt(
        system=prompts.offer_system(listing.site, language),
        user=prompts.judge_user(listing, detail, wish),
        schema=prompts.OFFER_SCHEMA,
        schema_name="seller_message",
        max_tokens=600,
    )
    raw, _, cost = await ask(provider, prompt, _RawOffer)
    return raw.message.strip(), cost


async def draft_offer(
    listing: Listing,
    wish: str,
    cfg: AiConfig,
    *,
    language: str,
    detail: ListingDetail | None = None,
    http: httpx.AsyncClient | None = None,
) -> str:
    """A message for the seller that the user copies and sends. We never send it."""
    async with _provider(cfg, http) as provider:
        message, _ = await offer_with(provider, listing, wish, language=language, detail=detail)
    return message
