"""Marktplaats URLs: reading a search link a person pasted, and building API requests.

CONTRACT STUB written by the lead; the T workstream implements the bodies. Signatures and
`SearchSpec` fields are fixed (see PLAN.md); add fields only with the lead's agreement.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from marktplaats_monitor.marktplaats.models import SiteKey


class SearchSpec(BaseModel):
    """Everything that defines one search on one site, independent of how it was entered."""

    model_config = ConfigDict(frozen=True)

    site: SiteKey = "nl"
    query: str | None = None
    l1_category_id: int | None = None
    l2_category_ids: tuple[int, ...] = ()
    attributes_by_id: tuple[int, ...] = ()
    # "key:value" pairs, e.g. "Language:all-languages". Never offeredSince: the client adds it.
    attributes_by_key: tuple[str, ...] = ()
    # "Key:from:to" with "null" for an open end, e.g. "PriceCents:null:5000".
    ranges: tuple[str, ...] = ()
    postcode: str | None = None
    distance_m: int | None = None
    seller_ids: tuple[int, ...] = ()


def parse_search_url(url: str) -> SearchSpec:
    raise NotImplementedError


def search_params(spec: SearchSpec, *, since_ms: int | None, offset: int = 0) -> list[tuple[str, str]]:
    raise NotImplementedError


def search_url(spec: SearchSpec) -> str:
    raise NotImplementedError


def listing_url(site: SiteKey, item_id: str) -> str:
    raise NotImplementedError


def app_listing_url(site: SiteKey, item_id: str) -> str:
    raise NotImplementedError


def site_of_url(url: str) -> SiteKey:
    raise NotImplementedError
