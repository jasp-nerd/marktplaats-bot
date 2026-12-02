"""Every request to Marktplaats goes through here.

CONTRACT STUB written by the lead; the T workstream implements it (the vinted-bot client in
git history is the model for pacing, error mapping and diagnosis). Signatures are fixed.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from marktplaats_monitor.marktplaats.models import Diagnosis, Listing, ListingDetail, SellerProfile, SiteKey
from marktplaats_monitor.marktplaats.urls import SearchSpec

# Marktplaats returns at most 30 rows per page whenever results are sorted, whatever limit
# is asked for, and floors the offset to a multiple of the limit. So pages are 30 rows.
PAGE_SIZE = 30


class SearchPage(BaseModel):
    model_config = ConfigDict(frozen=True)

    listings: tuple[Listing, ...]
    total: int


class MarktplaatsClient:
    async def search(self, spec: SearchSpec, *, since_ms: int | None, offset: int = 0) -> SearchPage:
        raise NotImplementedError

    async def listing(self, site: SiteKey, item_id: str) -> ListingDetail:
        raise NotImplementedError

    async def seller(self, site: SiteKey, seller_id: int) -> SellerProfile | None:
        raise NotImplementedError

    async def seller_listings(self, site: SiteKey, seller_id: int) -> list[Listing]:
        raise NotImplementedError

    async def diagnose(self, site: SiteKey) -> Diagnosis:
        raise NotImplementedError
