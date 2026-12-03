"""The app's one AI connection: saved without leaking the key, swapped live, off by default."""

from __future__ import annotations

import time
from collections.abc import Callable

import httpx
from pydantic import SecretStr

from marktplaats_monitor.ai.config import preset
from marktplaats_monitor.ai.hub import CONFIG_KEY, KEY_KEY, AiHub
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Decision
from marktplaats_monitor.marktplaats.models import Listing
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft
from tests.unit.test_ai_fakes import Endpoint, chat_reply, verdict_content


async def test_nothing_connected_answers_none(
    repo: Repo, make_listing: Callable[..., Listing]
) -> None:
    async with httpx.AsyncClient() as http:
        hub = AiHub(repo, http)
        await hub.load()
        assert hub.service is None
        assert await hub.judge(make_listing(), None, "racefiets", photos=False) is None


async def test_saving_keeps_the_key_out_of_the_config(repo: Repo) -> None:
    async with httpx.AsyncClient() as http:
        hub = AiHub(repo, http)
        await hub.save(preset("openrouter").config(api_key="sk-or-secret"), preset="openrouter")
        assert hub.service is not None
        assert hub.preset == "openrouter"
        stored = await repo.state.get(CONFIG_KEY)
        assert stored is not None
        assert "sk-or-secret" not in stored
        assert await repo.state.get(KEY_KEY) == "sk-or-secret"

        # A fresh hub (an app restart) gets the same connection back, key included.
        again = AiHub(repo, http)
        await again.load()
        cfg = await again.config()
        assert cfg is not None
        assert cfg.api_key == SecretStr("sk-or-secret")
        assert again.service is not None


async def test_disconnect_forgets_the_key(repo: Repo) -> None:
    async with httpx.AsyncClient() as http:
        hub = AiHub(repo, http)
        await hub.save(preset("openrouter").config(api_key="sk-or-secret"), preset="openrouter")
        await hub.disconnect()
        assert hub.service is None
        assert await repo.state.get(KEY_KEY) is None
        assert await hub.config() is None


async def test_a_keyless_local_model_saves_without_a_key(repo: Repo) -> None:
    async with httpx.AsyncClient() as http:
        hub = AiHub(repo, http)
        await hub.save(preset("ollama").config(), preset="ollama")
        assert await repo.state.get(KEY_KEY) is None
        assert hub.service is not None
        assert hub.service.slow


async def test_spend_is_kept_in_the_database_and_counted_once(
    repo: Repo, make_listing: Callable[..., Listing]
) -> None:
    """Every paid call is booked, a search plan included; the ledger survives a restart;
    and a verdict stored with its cost is not counted again on top of it."""
    plan = {"query": "racefiets", "refined_wish": "Racefiets"}
    endpoint = Endpoint(chat_reply(verdict_content(), cost=0.004), chat_reply(plan, cost=0.001))
    async with endpoint.client() as http:
        hub = AiHub(repo, http)
        await hub.save(preset("openrouter").config(api_key="sk-or-secret"), preset="openrouter")
        verdict = await hub.judge(make_listing(), None, "racefiets", photos=False)
        assert verdict is not None and hub.service is not None
        await hub.service.plan_search("racefiets", site="nl")
        found = await repo.searches.get(
            await repo.searches.add(
                SearchDraft(
                    name="Fiets",
                    source_url="https://www.marktplaats.nl/q/fiets/",
                    spec=SearchSpec(query="fiets"),
                )
            )
        )
        assert found is not None
        await repo.listings.record_check(
            found, [Decision(make_listing(), "sent")], at=int(time.time()), window_from_ms=None
        )
        await repo.ai.record(
            found.id, "nl:m1", wish_hash="w", model=verdict.model, decision=verdict.decision,
            verdict=verdict.model_dump(mode="json"), cost_usd=verdict.cost_usd,
        )  # fmt: skip

        again = AiHub(repo, http)
        await again.load()
        assert again.service is not None
        assert await again.service.budget.spent_today() == 0.005
