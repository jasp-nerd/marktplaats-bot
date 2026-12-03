"""From "describe what you want" to a search the person checks before it is saved.

The dashboard's new-search page and the bot's `/zoek` both start here. The model reads the
description with the site's own category names in front of it and answers with names
(`judge.SearchPlan`); this turns those names into the ids Marktplaats wants and keeps the
rest as the fields a search has: words, a price range, words to leave out, and the
description rewritten as the wish the AI judges each find against.

Nothing here saves anything. A plan is a proposal: the editor shows it filled in, the bot
shows it with the "Volgen" button, and only the person's own click keeps it.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from marktplaats_monitor.ai.judge import SearchPlan
from marktplaats_monitor.ai.service import AiService
from marktplaats_monitor.marktplaats import taxonomy
from marktplaats_monitor.marktplaats.models import SiteKey
from marktplaats_monitor.marktplaats.urls import SearchSpec


class PlannedSearch(BaseModel):
    """A search the AI proposes, in the units a search has."""

    model_config = ConfigDict(frozen=True)

    # Site, words and category; the price is kept apart, since the editor shows it as a
    # filter and the bot puts it in the request (`with_price`).
    spec: SearchSpec
    min_price_cents: int | None
    max_price_cents: int | None
    exclude_words: tuple[str, ...]
    # The description as a wish, for the AI verdict on every find.
    wish: str
    cost_usd: float | None

    def with_price(self) -> SearchSpec:
        """The request with the price range in it, as a pasted link would have it."""
        if self.min_price_cents is None and self.max_price_cents is None:
            return self.spec
        low = "null" if self.min_price_cents is None else self.min_price_cents
        high = "null" if self.max_price_cents is None else self.max_price_cents
        return self.spec.model_copy(update={"ranges": (f"PriceCents:{low}:{high}",)})


def category_names(site: SiteKey, *, compact: bool) -> dict[str, list[str]]:
    """The site's main categories with their subcategories, for the model to pick from.

    The whole tree is about 12,000 tokens. `compact` sends the main categories alone, for
    local models and CLIs, whose context is small and whose time per token is long.
    """
    return {
        main.name: [] if compact else [sub.name for sub in taxonomy.subcategories(site, main.id)]
        for main in taxonomy.categories(site)
    }


def _same(name: str | None, category: taxonomy.Category) -> bool:
    wanted = (name or "").strip().casefold()
    return bool(wanted) and wanted in {category.name.casefold(), category.short_name.casefold()}


def category_ids(plan: SearchPlan, site: SiteKey) -> tuple[int | None, int | None]:
    """The main and subcategory ids the plan names. A name the site does not have counts
    as none: a search in the wrong category finds nothing, one without a category still
    works on its words."""
    main = next((c for c in taxonomy.categories(site) if _same(plan.l1_category, c)), None)
    if main is None and plan.l2_category:
        # The subcategory alone is enough when it is unambiguous on the site.
        found = [
            sub
            for c in taxonomy.categories(site)
            for sub in taxonomy.subcategories(site, c.id)
            if _same(plan.l2_category, sub)
        ]
        if len(found) == 1:
            return found[0].parent_id, found[0].id
        return None, None
    if main is None:
        return None, None
    sub = next(
        (c for c in taxonomy.subcategories(site, main.id) if _same(plan.l2_category, c)), None
    )
    return main.id, sub.id if sub else None


def to_search(plan: SearchPlan, site: SiteKey) -> PlannedSearch:
    """The plan as a search's fields."""
    l1, l2 = category_ids(plan, site)
    spec = SearchSpec(
        site=site,
        query=plan.query or None,
        l1_category_id=l1,
        l2_category_ids=(l2,) if l2 is not None else (),
    )
    return PlannedSearch(
        spec=spec,
        min_price_cents=plan.price_min_cents,
        max_price_cents=plan.price_max_cents,
        exclude_words=plan.exclude_words,
        wish=plan.refined_wish,
        cost_usd=plan.cost_usd,
    )


async def suggest(
    service: AiService, description: str, *, site: SiteKey, language: str
) -> PlannedSearch:
    """Ask the model for a search that finds what `description` says. Raises AiError
    (BudgetExceededError when today's budget is spent), so the caller can say why."""
    plan = await service.plan_search(
        description,
        site=site,
        categories=category_names(site, compact=service.slow),
        language=language,
    )
    return to_search(plan, site)
