"""Categories and filters: what the search builder offers, and what a category link means.

The category tree (36 top-level categories, about two thousand subcategories) ships with
the app in `categories.json`, so a pasted link such as `/l/fietsen-en-brommers/
fietsen-racefietsen/` resolves without a request, and the dashboard can list categories
offline. The ids are the same on all three sites; the slugs and names are each site's own
(2dehands and 2ememain show the same tree in Dutch and in French, and some Belgian slugs
differ from the Dutch ones: `immo`, not `huizen-en-kamers`).

The data comes from the search API itself: each category's search lists its
subcategories (`searchCategoryOptions`), the approach marktplaats-mcp
(github.com/jasp-nerd/marktplaats-mcp, MIT) uses for its vendored tree, which in turn
started from jensjeflensje/marktplaats-py (MIT). Its ids were checked against
marktplaats-mcp's copy when this file was made: every one of its 1954 subcategories is
here with the same id. Refresh with `python -m marktplaats_monitor.marktplaats.taxonomy`.

Filters (condition, delivery, brand...) differ per category and come with counts, so they
are read live from a search instead (`parse_facets`, used by `MarktplaatsClient.facets`).
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any, Final, Literal, get_args

from pydantic import BaseModel, ConfigDict

from marktplaats_monitor.marktplaats import headers as hdr
from marktplaats_monitor.marktplaats.models import SiteKey
from marktplaats_monitor.marktplaats.transport import HttpxTransport

_DATA_FILE: Final = Path(__file__).parent / "categories.json"

# Facets the search builder should not offer. The monitor sets `offeredSince` itself on
# every request, and categories come from the vendored tree.
_HIDDEN_FACETS: Final = frozenset({"offeredSince", "RelevantCategories"})


class Category(BaseModel):
    """One category as a site shows it: the id the API wants, the slug its links use."""

    model_config = ConfigDict(frozen=True)

    id: int
    slug: str
    name: str
    # None for a top-level (L1) category.
    parent_id: int | None = None

    @property
    def short_name(self) -> str:
        """The last part of a name the site writes as a path ("Fietsen | Racefietsen"):
        what a person would call a search in it."""
        return self.name.rsplit(" | ", 1)[-1]


class FacetValue(BaseModel):
    """One option of a filter, as the search builder offers it.

    Options with an `id` go into `SearchSpec.attributes_by_id`. A few have none (the
    Belgian `Language` filter, for one) and go into `attributes_by_key` as
    `"<facet key>:<value key>"` instead.
    """

    model_config = ConfigDict(frozen=True)

    id: int | None
    key: str
    label: str
    count: int | None = None


class Facet(BaseModel):
    """A filter offered for a search, with its options and how many listings each has."""

    model_config = ConfigDict(frozen=True)

    key: str
    label: str
    # "options": pick values below. "range": a from/to number, sent as `ranges`
    # ("PriceCents:<from>:<to>", with "null" for an open end).
    kind: Literal["options", "range"]
    single_select: bool = False
    values: tuple[FacetValue, ...] = ()


@cache
def _tree() -> dict[SiteKey, tuple[Category, ...]]:
    payload: dict[str, Any] = json.loads(_DATA_FILE.read_text(encoding="utf-8"))
    tree: dict[SiteKey, tuple[Category, ...]] = {}
    for site in get_args(SiteKey):
        flat: list[Category] = []
        for l1_id, slug, name, children in payload["sites"][site]:
            flat.append(Category(id=l1_id, slug=slug, name=name))
            flat.extend(
                Category(id=c_id, slug=c_slug, name=c_name, parent_id=l1_id)
                for c_id, c_slug, c_name in children
            )
        tree[site] = tuple(flat)
    return tree


def categories(site: SiteKey) -> tuple[Category, ...]:
    """The top-level categories, in the site's own order (alphabetical in its language)."""
    return tuple(c for c in _tree()[site] if c.parent_id is None)


def subcategories(site: SiteKey, l1_id: int) -> tuple[Category, ...]:
    return tuple(c for c in _tree()[site] if c.parent_id == l1_id)


def category(site: SiteKey, category_id: int) -> Category | None:
    return next((c for c in _tree()[site] if c.id == category_id), None)


def l1_by_slug(site: SiteKey, slug: str) -> Category | None:
    return next((c for c in categories(site) if c.slug == slug), None)


def l2_by_slug(site: SiteKey, l1_id: int, slug: str) -> Category | None:
    return next((c for c in subcategories(site, l1_id) if c.slug == slug), None)


def parse_facets(payload: dict[str, Any]) -> tuple[Facet, ...]:
    """The filters a search response offers, in the order the site shows them.

    Facet types other than option groups and ranges are skipped: they are categories
    (which the vendored tree covers) or kinds the builder has no control for yet.
    """
    facets: list[Facet] = []
    for raw in payload.get("facets") or []:
        if not isinstance(raw, dict) or raw.get("key") in _HIDDEN_FACETS:
            continue
        key = raw.get("key")
        if not isinstance(key, str):
            continue
        label = raw["label"] if isinstance(raw.get("label"), str) else key
        if raw.get("type") == "AttributeRangeFacet":
            facets.append(Facet(key=key, label=label, kind="range"))
        elif raw.get("type") == "AttributeGroupFacet":
            values = tuple(
                FacetValue(
                    id=value.get("attributeValueId"),
                    key=str(value.get("attributeValueKey", "")),
                    label=str(value.get("attributeValueLabel") or value.get("attributeValueKey")),
                    count=value.get("histogramCount"),
                )
                for value in raw.get("attributeGroup") or []
                if isinstance(value, dict) and value.get("attributeValueKey")
            )
            facets.append(
                Facet(
                    key=key,
                    label=label,
                    kind="options",
                    single_select=bool(raw.get("singleSelect")),
                    values=values,
                )
            )
    return tuple(facets)


_SITE_HOSTS: Final[dict[SiteKey, str]] = {
    "nl": "https://www.marktplaats.nl",
    "be-nl": "https://www.2dehands.be",
    "be-fr": "https://www.2ememain.be",
}


async def _category_options(
    transport: HttpxTransport, site: SiteKey, params: list[tuple[str, str]]
) -> list[dict[str, Any]]:
    await asyncio.sleep(1)
    response = await transport.request(
        "GET", f"{_SITE_HOSTS[site]}/lrp/api/search", headers=hdr.json_headers(site), params=params
    )
    if response.status_code != 200:  # noqa: PLR2004
        raise RuntimeError(f"{_SITE_HOSTS[site]} answered {response.status_code}")
    options: list[dict[str, Any]] = response.json()["searchCategoryOptions"]
    return options


async def _fetch_tree() -> dict[str, Any]:
    """Read the whole tree from the live sites: one search per category per site.

    About 110 requests, a second apart. Used only to refresh the vendored file.
    """
    transport = HttpxTransport()
    sites: dict[str, list[Any]] = {}
    try:
        for site in get_args(SiteKey):
            top = await _category_options(transport, site, [("query", "a"), ("limit", "1")])
            rows: list[Any] = []
            for l1 in (o for o in top if not o.get("parentId")):
                children = await _category_options(
                    transport, site, [("l1CategoryId", str(l1["id"])), ("limit", "1")]
                )
                rows.append(
                    [
                        l1["id"],
                        l1["key"],
                        l1["fullName"],
                        [
                            [c["id"], c["key"], c["fullName"]]
                            for c in children
                            if c.get("parentId") == l1["id"]
                        ],
                    ]
                )
                print(site, l1["key"], file=sys.stderr)
            sites[site] = rows
    finally:
        await transport.aclose()
    return {"fetched": datetime.now(UTC).date().isoformat(), "sites": sites}


def _write(tree: dict[str, Any]) -> None:
    """One top-level category per line, so a refresh reads as a small diff."""
    lines = [
        "{",
        f'"fetched": {json.dumps(tree["fetched"])},',
        '"sites": {',
    ]
    for s_index, (site, rows) in enumerate(tree["sites"].items()):
        lines.append(f"{json.dumps(site)}: [")
        lines.extend(
            json.dumps(row, ensure_ascii=False, separators=(",", ":"))
            + ("," if r_index < len(rows) - 1 else "")
            for r_index, row in enumerate(rows)
        )
        lines.append("]" + ("," if s_index < len(tree["sites"]) - 1 else ""))
    lines += ["}", "}"]
    _DATA_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    _write(asyncio.run(_fetch_tree()))
