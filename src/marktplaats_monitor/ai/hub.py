"""The one AI connection the running app uses, saved in the database and swapped live.

The dashboard's setup wizard and settings page write the connection here; the engine asks
it for verdicts (it is the engine's `AiJudge`); the Telegram bot asks it for offer drafts.
When nothing is connected every call answers None, so the rest of the app never has to ask
whether AI is on.

The key lives in the `state` table next to the Telegram token, never in the settings the
dashboard shows back, and never in logs.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time

import httpx
from pydantic import SecretStr, ValidationError

from marktplaats_monitor.ai.config import AiConfig
from marktplaats_monitor.ai.judge import Verdict
from marktplaats_monitor.ai.service import AiService
from marktplaats_monitor.db import Repo
from marktplaats_monitor.log import get_logger
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail

log = get_logger(__name__)

CONFIG_KEY = "ai.config"
KEY_KEY = "ai.api_key"
PRESET_KEY = "ai.preset"


class RepoSpendStore:
    """The spend ledger in the database (`ai_spend`), so the budget survives a restart.

    The service books every paid answer here as it arrives: verdicts, search plans, offer
    drafts and connection tests, and replies that ended in an error. Verdicts keep their
    own cost too, for showing; the budget reads only this.
    """

    def __init__(self, repo: Repo) -> None:
        self._repo = repo

    async def spent_on(self, day: date) -> float:
        start = int(datetime.combine(day, time.min).astimezone().timestamp())
        _, cost = await self._repo.ai.spent_since(start)
        return cost

    async def add(self, day: date, usd: float) -> None:
        # Booked now, which is on `day`: the budget only ever adds to today.
        del day
        await self._repo.ai.add_spend(usd)


class AiHub:
    """Holds the current `AiService`, or none, and persists what the person connected."""

    def __init__(self, repo: Repo, http: httpx.AsyncClient) -> None:
        self._repo = repo
        self._http = http
        self._service: AiService | None = None
        self._preset: str | None = None
        self._lock = asyncio.Lock()

    @property
    def service(self) -> AiService | None:
        """The live connection, for the dashboard's test, model list and search planner."""
        return self._service

    @property
    def preset(self) -> str | None:
        """Which wizard preset the connection came from ('openrouter', 'ollama' ...)."""
        return self._preset

    async def config(self) -> AiConfig | None:
        """The saved connection, key included, or None when AI was never connected."""
        raw = await self._repo.state.get(CONFIG_KEY)
        if not raw:
            return None
        try:
            cfg = AiConfig.model_validate_json(raw)
        except ValidationError:
            log.warning("ai.config_unreadable")
            return None
        key = await self._repo.state.get(KEY_KEY)
        return cfg.model_copy(update={"api_key": SecretStr(key) if key else None})

    async def load(self) -> None:
        """Build the service from what is saved. Called at startup and after every change."""
        async with self._lock:
            cfg = await self.config()
            self._preset = await self._repo.state.get(PRESET_KEY)
            if cfg is None:
                self._service = None
                return
            language = (await self._repo.settings.get()).language or "nl"
            self._service = AiService(
                cfg, self._http, language=language, spend=RepoSpendStore(self._repo)
            )
            log.info("ai.connected", provider=cfg.provider, model=cfg.model)

    async def save(self, cfg: AiConfig, *, preset: str | None) -> None:
        """Keep a new connection and start using it at once."""
        await self._repo.state.set(
            CONFIG_KEY, cfg.model_dump_json(exclude={"api_key"}, exclude_none=True)
        )
        if cfg.api_key is not None:
            await self._repo.state.set(KEY_KEY, cfg.api_key.get_secret_value())
        else:
            await self._repo.state.delete(KEY_KEY)
        if preset:
            await self._repo.state.set(PRESET_KEY, preset)
        else:
            await self._repo.state.delete(PRESET_KEY)
        await self.load()

    async def disconnect(self) -> None:
        """Forget the connection and its key. Searches keep their wishes for next time."""
        for key in (CONFIG_KEY, KEY_KEY, PRESET_KEY):
            await self._repo.state.delete(key)
        await self.load()
        log.info("ai.disconnected")

    async def judge(
        self, listing: Listing, detail: ListingDetail | None, wish: str, *, photos: bool
    ) -> Verdict | None:
        """The engine's `AiJudge`: a verdict, or None when AI is off, failing or over budget."""
        service = self._service
        if service is None:
            return None
        return await service.judge(listing, detail, wish, photos=photos)
