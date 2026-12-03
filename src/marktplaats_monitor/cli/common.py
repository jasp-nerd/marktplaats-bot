"""What every command needs: the database, the Marktplaats client, how this copy runs."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import sqlite3
from collections.abc import AsyncIterator
from typing import Any

from pydantic import ValidationError

from marktplaats_monitor import __version__, control
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Database, Repo, apply_pending
from marktplaats_monitor.engine.update import releases
from marktplaats_monitor.engine.update.detect import Install, detect

TROUBLESHOOTING = (
    "https://github.com/jasp-nerd/marktplaats-monitor/blob/main/docs/troubleshooting.md"
)

Subparsers = argparse._SubParsersAction


@contextlib.asynccontextmanager
async def open_repo(settings: Settings, *, migrate: bool = True) -> AsyncIterator[Repo]:
    """The database, brought up to date first unless a command must not write to it."""
    async with Database(settings.db_path) as db:
        if migrate:
            await apply_pending(db)
        yield Repo(db, keep_raw=settings.keep_raw_json)


def install(settings: Settings) -> Install:
    """How this copy was installed, as the running service sees it: typed in a terminal,
    MARKTPLAATS_MONITOR_SUPERVISED isn't set, but the installer's service still restarts it."""
    found = detect(settings)
    if found.supervisor is None and (service := control.installed_service(settings)):
        return dataclasses.replace(found, supervisor=service.value)
    return found


async def update_facts(settings: Settings) -> dict[str, Any]:
    async with open_repo(settings, migrate=False) as repo:
        return await releases.update_facts(repo, install(settings))


class VersionAction(argparse.Action):
    """`--version`, plus a line when a newer release is out and how to get it.

    The line is what tells a script or an AI agent looking after the app that it is behind;
    without a database to read (not set up yet), the version alone is printed.
    """

    def __call__(self, parser: argparse.ArgumentParser, *_: Any, **__: Any) -> None:
        print(f"marktplaats-monitor {__version__}")
        with contextlib.suppress(ValidationError, OSError, sqlite3.Error):
            settings = Settings()
            if settings.db_path.exists():
                facts = asyncio.run(update_facts(settings))
                if facts["update_available"]:
                    print(f"Version {facts['latest_version']} is out. {facts['how_to_update']}")
        parser.exit()
