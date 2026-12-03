"""Running the app and looking after it: run, migrate, status, heartbeat, backup, and a
new dashboard password."""

from __future__ import annotations

import argparse
import asyncio
import sqlite3
import sys
import time
from pathlib import Path

from marktplaats_monitor import __version__
from marktplaats_monitor.cli.common import Subparsers, install, open_repo
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Database, apply_pending
from marktplaats_monitor.engine import health
from marktplaats_monitor.engine.update import releases
from marktplaats_monitor.engine.watchdog import SITE_NAMES

COMMANDS = frozenset({"run", "migrate", "status", "heartbeat", "backup", "reset-password"})


def add_parsers(sub: Subparsers[argparse.ArgumentParser]) -> None:
    run_ = sub.add_parser("run", help="Start watching. This is what the container runs.")
    run_.add_argument(
        "--open", action="store_true", help="Open the dashboard in your browser once it is up."
    )
    sub.add_parser("migrate", help="Create or update the database, then exit.")
    sub.add_parser("status", help="Show how each search is doing.")
    sub.add_parser("heartbeat", help="Exit 0 if the app is alive. Used by the health check.")
    backup = sub.add_parser(
        "backup",
        help="Copy the database to a file, safely, even while the app is running.",
    )
    backup.add_argument("file", help="Where to write the copy, such as monitor-backup.db.")
    sub.add_parser(
        "reset-password",
        help="Give the dashboard a new password and print it, for when the old one is lost.",
    )


async def run(settings: Settings, args: argparse.Namespace) -> int:
    match args.command:
        case "run":
            # The dashboard, the bot and the senders load only for the command that runs them.
            from marktplaats_monitor import app  # noqa: PLC0415

            return await app.run(settings, open_browser=args.open)
        case "migrate":
            return await _cmd_migrate(settings)
        case "status":
            return await _cmd_status(settings)
        case "heartbeat":
            return await _cmd_heartbeat(settings)
        case "backup":
            return await _cmd_backup(settings, args.file)
        case _:
            return await _cmd_reset_password(settings)


async def _cmd_migrate(settings: Settings) -> int:
    async with Database(settings.db_path) as db:
        applied = await apply_pending(db)
    print(f"Database ready at {settings.db_path} ({applied} migration(s) applied).")
    return 0


async def _cmd_heartbeat(settings: Settings) -> int:
    async with open_repo(settings, migrate=False) as repo:
        return 0 if await health.is_alive(repo) else 1


async def _cmd_status(settings: Settings) -> int:
    async with open_repo(settings) as repo:
        snapshot = await health.snapshot(repo)
        facts = await releases.update_facts(repo, install(settings))

    print("Running." if snapshot.alive else "Not running (or not checking any more).")
    version = f"Version {__version__}."
    if facts["update_available"]:
        version += f" Version {facts['latest_version']} is out. {facts['how_to_update']}"
    print(version)
    if not snapshot.searches:
        print("No searches set up yet.")
        return 0

    now = int(time.time())
    for search in snapshot.searches:
        state = search.state
        print(f"\n{search.search.name} [{search.status}], {SITE_NAMES[search.search.site]}")
        print(f"  {search.describe('en')}")
        print(f"  last successful check: {_ago(state.last_success_at, now)}")
        print(f"  last new listing:      {_ago(state.last_new_at, now)}")
        if state.blocks or state.rate_limits:
            print(f"  refused {state.blocks} times, rate limited {state.rate_limits} times")
    if snapshot.queued_notifications:
        print(f"\n{snapshot.queued_notifications} notification(s) waiting to send.")
    return 0


def _ago(at: int | None, now: int) -> str:
    return f"{now - at}s ago" if at is not None else "never"


async def _cmd_reset_password(settings: Settings) -> int:
    """A new dashboard password, printed once, every browser signed out.

    A new password rather than none: phone access may be on, and the dashboard must never
    be open to the network without one. Takes effect in a running app at once, since the
    dashboard reads its password on every request.
    """
    from marktplaats_monitor.web import security  # noqa: PLC0415 - loads FastAPI, which most commands skip

    if security.password_from_env(settings):
        print(
            "The dashboard's password is MARKTPLAATS_MONITOR_WEB_AUTH_TOKEN, set in this copy's "
            "environment or .env file. Look it up or change it there, then restart.",
            file=sys.stderr,
        )
        return 2
    password = security.suggest_password()
    async with open_repo(settings) as repo:
        await security.set_password(repo, password)
    print(f"The dashboard's new password is:\n\n  {password}\n")
    print("Every browser and phone has been signed out and asks for it once.")
    print("Change it to one of your own in Settings, Password.")
    return 0


async def _cmd_backup(settings: Settings, target: str) -> int:
    """A consistent copy of the database, taken through SQLite's own backup.

    Copying app.db by hand while the app runs copies a file whose recent changes still
    sit in app.db-wal beside it, which is how a documented backup came out empty.
    """
    path = Path(target)
    if await asyncio.to_thread(path.exists):
        print(f"{target} already exists; pick a new file name.", file=sys.stderr)
        return 2
    if not await asyncio.to_thread(settings.db_path.exists):
        print(f"There is no database at {settings.db_path} yet.", file=sys.stderr)
        return 1
    async with Database(settings.db_path) as db:
        try:
            await db.backup_to(path)
        except sqlite3.OperationalError as exc:
            print(
                f"Couldn't write the backup to {target} ({exc}). Pick a folder you can write "
                "to, such as your home folder.",
                file=sys.stderr,
            )
            return 1
    print(f"Backed up {settings.db_path} to {target}.")
    return 0
