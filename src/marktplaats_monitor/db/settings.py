"""Preferences, the app's own bookkeeping, and dashboard sessions.

Three tables for three kinds of thing that vinted-bot kept in one key-value junk drawer:

* `settings`: what a person chose in the dashboard, read and written as one typed
  `AppSettings`, so a misspelt key or a "yes" where a bool belongs cannot get in.
* `state`: the app's own notes to itself (heartbeat, update progress, telemetry ids, the
  Telegram token), plain strings by key.
* `web_sessions`: one row per logged-in browser, instead of a JSON blob rewritten on every
  request.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from marktplaats_monitor import validation
from marktplaats_monitor.db.codec import dumps, now
from marktplaats_monitor.db.connection import Database
from marktplaats_monitor.db.models import SupportState
from marktplaats_monitor.rules import checked

Theme = Literal["system", "light", "dark"]
Language = Literal["nl", "en", "fr"]

HEARTBEAT_KEY = "heartbeat_at"


class AppSettings(BaseModel):
    """Preferences people change from the dashboard, as opposed to process settings."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    # None: the process default (MARKTPLAATS_MONITOR_TIMEZONE, TZ, or the computer's own).
    timezone: str | None = None
    # None: whatever the browser asks for.
    language: Language | None = None
    theme: Theme = "system"
    # Pinged on every heartbeat while searches are making progress (healthchecks.io).
    healthcheck_url: str | None = None
    update_check: bool = True
    # Install a newer release by itself, in the small hours.
    auto_update: bool = False
    # The "24% under typical" badge on finds and in alerts.
    deal_badges: bool = True
    onboarded: bool = False
    # macOS only: keep the Mac from sleeping while the app runs. None: not chosen yet.
    keep_awake: bool | None = None

    @field_validator("timezone", mode="before")
    @classmethod
    def _timezone(cls, value: Any) -> str | None:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return validation.parse_timezone(str(value))

    @field_validator("healthcheck_url", mode="before")
    @classmethod
    def _healthcheck(cls, value: Any) -> str | None:
        cleaned = str(value or "").strip()
        if not cleaned:
            return None
        if not cleaned.startswith(("http://", "https://")):
            raise validation.InvalidInputError(
                "healthcheck_url", "The health check address must start with https://."
            )
        return cleaned


class Settings:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def get(self) -> AppSettings:
        """The dashboard's preferences, with defaults for anything never set."""
        rows = await self._db.fetch_all("SELECT key, value_json FROM settings")
        values: dict[str, Any] = {}
        for row in rows:
            if row["key"] in AppSettings.model_fields:
                values[row["key"]] = json.loads(row["value_json"])
        return AppSettings.model_validate(values)

    async def update(self, **changes: Any) -> AppSettings:
        """Change some preferences. Raises `InvalidInputError` for a value that cannot be one."""
        unknown = set(changes) - set(AppSettings.model_fields)
        if unknown:
            raise validation.InvalidInputError(sorted(unknown)[0], "There is no such setting.")
        current = await self.get()
        updated = checked(AppSettings, {**current.model_dump(), **changes})
        at = now()
        await self._db.execute_many(
            "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, "
            "updated_at = excluded.updated_at",
            [(key, dumps(getattr(updated, key)), at) for key in changes],
        )
        return updated

    async def support(self, state: State) -> SupportState:
        """Where the dashboard's request for support stands."""
        last_alert = await self._db.fetch_value(
            "SELECT MAX(sent_at) FROM outbox WHERE status = 'sent'"
        )
        return SupportState(
            times_shown=int(await state.get("support_times_shown") or 0),
            last_shown_at=int(await state.get("support_last_shown_at") or 0),
            opted_out=await state.get("support_opted_out") == "1",
            last_alert_at=int(last_alert) if last_alert is not None else None,
        )


class State:
    """The app's own notes to itself, as strings by key."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def get(self, key: str) -> str | None:
        value = await self._db.fetch_value("SELECT value FROM state WHERE key = ?", (key,))
        return str(value) if value is not None else None

    async def set(self, key: str, value: str) -> None:
        await self._db.execute(
            "INSERT INTO state (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    async def delete(self, key: str) -> None:
        await self._db.execute("DELETE FROM state WHERE key = ?", (key,))

    async def heartbeat(self, at: int | None = None) -> None:
        await self.set(HEARTBEAT_KEY, str(at if at is not None else now()))

    async def heartbeat_at(self) -> int | None:
        raw = await self.get(HEARTBEAT_KEY)
        return int(raw) if raw else None


class WebSessions:
    """Logged-in dashboard browsers, keyed by a hash of their cookie."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def create(self, token_hash: str, *, expires_at: int) -> None:
        at = now()
        await self._db.execute(
            "INSERT INTO web_sessions (token_hash, created_at, last_seen_at, expires_at) "
            "VALUES (?, ?, ?, ?)",
            (token_hash, at, at, expires_at),
        )

    async def valid(self, token_hash: str, *, at: int | None = None) -> bool:
        """Whether a session exists and has not expired; a valid one is marked as seen."""
        moment = at if at is not None else now()
        changed = await self._db.execute(
            "UPDATE web_sessions SET last_seen_at = ? WHERE token_hash = ? AND expires_at > ?",
            (moment, token_hash, moment),
        )
        return changed > 0

    async def delete(self, token_hash: str) -> None:
        await self._db.execute("DELETE FROM web_sessions WHERE token_hash = ?", (token_hash,))

    async def delete_all(self) -> int:
        """Log every browser out, as a password change or reset should."""
        return await self._db.execute("DELETE FROM web_sessions")
