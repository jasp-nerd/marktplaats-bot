from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from marktplaats_monitor.marktplaats.models import SiteKey
from marktplaats_monitor.marktplaats.taxonomy import (
    categories,
    category,
    l1_by_slug,
    l2_by_slug,
    parse_facets,
    subcategories,
)

FIXTURES = Path(__file__).parent.parent / "fixtures" / "marktplaats"


def search_body(name: str) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))[
        "body"
    ]
    return payload


@pytest.mark.parametrize("site", ["nl", "be-nl", "be-fr"])
def test_every_site_has_the_36_top_level_categories(site: SiteKey) -> None:
    assert len(categories(site)) == 36


@pytest.mark.parametrize("site", ["nl", "be-nl", "be-fr"])
def test_every_top_level_category_has_subcategories(site: SiteKey) -> None:
    assert all(subcategories(site, c.id) for c in categories(site))


def test_names_are_in_the_sites_language() -> None:
    names = [found.name for site in ("nl", "be-fr") if (found := category(site, 445))]
    assert names == ["Fietsen en Brommers", "Vélos & Vélomoteurs"]


def test_subcategory_knows_its_parent() -> None:
    racefietsen = category("nl", 464)
    assert racefietsen is not None and racefietsen.parent_id == 445


def test_a_subcategory_has_a_short_name_for_a_search() -> None:
    racefietsen = category("nl", 464)
    assert racefietsen is not None
    assert (racefietsen.name, racefietsen.short_name) == ("Fietsen | Racefietsen", "Racefietsen")


def test_slug_lookup_is_per_site() -> None:
    # The same category, under its Dutch and its Belgian slug.
    assert (l1_by_slug("nl", "huizen-en-kamers"), l1_by_slug("be-nl", "immo")) != (None, None)
    assert l1_by_slug("nl", "immo") is None


def test_subcategory_slug_is_looked_up_within_its_parent() -> None:
    found = l2_by_slug("nl", 445, "fietsen-racefietsen")
    assert found is not None and found.id == 464


def test_unknown_category_is_none() -> None:
    assert category("nl", 999_999) is None


def test_facets_offer_options_with_ids_and_counts() -> None:
    facets = {f.key: f for f in parse_facets(search_body("search_nl"))}
    condition = facets["condition"]
    assert (condition.kind, [v.id for v in condition.values]) == (
        "options",
        [30, 14050, 31, 32, 13940],
    )
    assert all(v.count is not None for v in condition.values)


def test_price_is_a_range_facet() -> None:
    facets = {f.key: f for f in parse_facets(search_body("search_nl"))}
    assert facets["PriceCents"].kind == "range"


def test_offered_since_and_categories_are_not_offered_as_filters() -> None:
    keys = {f.key for f in parse_facets(search_body("search_nl"))}
    assert keys.isdisjoint({"offeredSince", "RelevantCategories"})


def test_facets_ignore_shapes_they_do_not_know() -> None:
    payload = {
        "facets": [{"key": "x", "type": "SomethingNew"}, "junk", {"type": "AttributeGroupFacet"}]
    }
    assert parse_facets(payload) == ()
