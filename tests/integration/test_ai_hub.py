"""The app's one AI connection: saved without leaking the key, swapped live, off by default."""

from __future__ import annotations

from collections.abc import Callable

import httpx
from pydantic import SecretStr

from marktplaats_monitor.ai.config import preset
from marktplaats_monitor.ai.hub import CONFIG_KEY, KEY_KEY, AiHub
from marktplaats_monitor.db import Repo
from marktplaats_monitor.marktplaats.models import Listing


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
