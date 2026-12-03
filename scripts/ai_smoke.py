"""Live smoke test of the AI verdict against real Marktplaats listings. Not part of CI.

Fetches the newest "racefiets" listings, then through OpenRouter: tests the connection,
judges three listings as text, judges them again with photos, answers a repeat from the
cache, plans a search from a wish and drafts one offer. Prints latency, cost and verdicts.
Spends well under $0.05 with the default model.

    OPENROUTER_API_KEY=... uv run python scripts/ai_smoke.py
    uv run python scripts/ai_smoke.py --env-file path/to/secrets.env
    uv run python scripts/ai_smoke.py --rows saved_search_rows.json   # when Marktplaats blocks

The key is read from the environment or the env file and never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import httpx
from pydantic import SecretStr

from marktplaats_monitor.ai.config import AiConfig
from marktplaats_monitor.ai.judge import Verdict
from marktplaats_monitor.ai.service import AiService
from marktplaats_monitor.marktplaats.models import Listing

SEARCH = (
    "https://www.marktplaats.nl/lrp/api/search?query=racefiets"
    "&sortBy=SORT_INDEX&sortOrder=DECREASING&limit=30"
)
WISH = (
    "Racefiets voor iemand van 1,80 m (framemaat ongeveer 55-57). Max €300. "
    "Liefst Shimano 105 of beter. Geen damesfiets, geen kinderfiets, geen losse onderdelen."
)


def read_key(env_file: Path | None) -> str:
    if key := os.environ.get("OPENROUTER_API_KEY"):
        return key
    if env_file is None:
        sys.exit("Set OPENROUTER_API_KEY or pass --env-file.")
    for line in env_file.read_text().splitlines():
        name, _, value = line.partition("=")
        if name.strip().removeprefix("export ").strip() == "OPENROUTER_API_KEY":
            return value.strip().strip("\"'")
    sys.exit(f"No OPENROUTER_API_KEY in {env_file}.")


def to_listing(row: dict[str, Any]) -> Listing:
    """Just enough of a search row for the AI; the real parser is marktplaats/client.py."""
    price = row.get("priceInfo") or {}
    seller = row.get("sellerInformation") or {}
    attributes = {a["key"]: a["value"] for a in row.get("attributes") or [] if "value" in a}
    return Listing(
        item_id=row["itemId"],
        site="nl",
        title=row["title"],
        url="https://www.marktplaats.nl" + row.get("vipUrl", ""),
        description=row.get("description"),
        price_cents=price.get("priceCents") or None,
        price_type=price.get("priceType", "UNKNOWN"),
        city=(row.get("location") or {}).get("cityName"),
        date_label=row.get("date"),
        seller_id=seller.get("sellerId"),
        seller_name=seller.get("sellerName"),
        seller_verified=bool(seller.get("isVerified")),
        photo_urls=tuple(p["url"] for p in row.get("pictures") or [] if p.get("url")),
        attributes=attributes,
        condition=attributes.get("condition"),
        delivery=attributes.get("delivery"),
        promoted=row.get("priorityProduct", "NONE") != "NONE",
    )


def euros(cents: int | None) -> str:
    return "-" if cents is None else f"€{cents / 100:.0f}"


def show(listing: Listing, verdict: Verdict | None, label: str) -> None:
    print(f"\n[{label}] {listing.title[:70]} ({euros(listing.price_cents)}, {listing.price_type})")
    if verdict is None:
        print("  no verdict")
        return
    print(f"  {verdict.decision.upper()}: {verdict.summary}")
    print(f"  {verdict.ms} ms, ${verdict.cost_usd or 0:.5f}, model {verdict.model}")
    for requirement in verdict.requirements:
        print(f"  - [{requirement.status}] {requirement.text}")
    fair = f"{euros(verdict.fair_price_low_cents)}-{euros(verdict.fair_price_high_cents)}"
    print(f"  fair price (estimate) {fair}, {verdict.price_label}")
    for flag in verdict.red_flags:
        print(f"  ! {flag}")
    if verdict.ask_seller:
        print(f"  ask: {verdict.ask_seller}")


async def search_rows(http: httpx.AsyncClient, saved: Path | None) -> list[dict[str, Any]]:
    if saved is not None:
        rows: list[dict[str, Any]] = json.loads(await asyncio.to_thread(saved.read_text))
        return rows
    response = await http.get(SEARCH, timeout=15)
    response.raise_for_status()
    listings: list[dict[str, Any]] = response.json()["listings"]
    return listings


async def main(env_file: Path | None, saved: Path | None, count: int, model: str) -> None:
    cfg = AiConfig(api_key=SecretStr(read_key(env_file)), model=model, daily_budget_usd=0.20)
    async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0"}) as http:
        rows = [
            r
            for r in await search_rows(http, saved)
            if (r.get("priceInfo") or {}).get("priceCents")
        ]
        listings = [to_listing(row) for row in rows[:count]]

        service = AiService(cfg, http, language="nl")
        print("connection:", (await service.test_connection()).model_dump())

        timings: list[int] = []
        for photos in (False, True):
            verdicts = await asyncio.gather(
                *(service.judge(listing, None, WISH, photos=photos) for listing in listings)
            )
            for listing, verdict in zip(listings, verdicts, strict=True):
                show(listing, verdict, "photos" if photos else "text")
                if verdict:
                    timings.append(verdict.ms)

        started = time.monotonic()
        await service.judge(listings[0], None, WISH, photos=False)
        print(f"\ncache hit in {(time.monotonic() - started) * 1000:.1f} ms")

        plan = await service.plan_search(WISH, site="nl")
        print("\nsearch plan:", plan.model_dump())

        offer = await service.draft_offer(listings[0], WISH)
        print("\noffer draft:", offer)

        print(
            f"\nverdicts: median {statistics.median(timings)} ms, max {max(timings)} ms;"
            f" spent ${await service.budget.spent_today():.4f}"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--rows", type=Path, help="search rows saved as a JSON list")
    parser.add_argument("--count", type=int, default=3)
    parser.add_argument("--model", default="anthropic/claude-haiku-5.5")
    args = parser.parse_args()
    asyncio.run(main(args.env_file, args.rows, args.count, args.model))
