"""Automatic updates: when to install a waiting release, and whether a new install should.

An update interrupts alerts for a minute, so it happens in the quietest hour on the app's
own clock, never while an alert is on its way out, and at most once a day per release (a
failure waits for tomorrow, not ten minutes).
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime
from zoneinfo import ZoneInfo

from marktplaats_monitor.db import Repo
from marktplaats_monitor.engine.update.detect import Install
from marktplaats_monitor.engine.update.releases import is_newer, latest_version
from marktplaats_monitor.engine.update.runner import Updater, UpdateRefusedError
from marktplaats_monitor.log import get_logger

log = get_logger(__name__)

# Automatic updates happen in this hour of the app's own time zone, when the fewest new
# listings appear and a minute without alerts costs the least.
QUIET_HOUR = 4
AUTO_CHECK_EVERY_S = 600.0

_AUTO_TRIED_KEY = "update_auto_tried"
_AUTO_DEFAULTED_KEY = "update_auto_defaulted"


async def run_automatically(updater: Updater, stop: asyncio.Event) -> None:
    """Every few minutes, install a waiting release if the person asked for that.

    The first look comes one interval after starting, not at once: a copy that just
    started has had no chance to send what it found, and the Windows launcher reads an
    exit in its first seconds as a failed start rather than an update.
    """
    while True:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=AUTO_CHECK_EVERY_S)
        if stop.is_set():
            return
        try:
            await maybe_update(updater, datetime.now().astimezone())
        except UpdateRefusedError as exc:
            log.info("update.auto_skipped", reason=exc.note.key)
        except Exception:
            # A locked database or a broken note must not end the loop: tomorrow's
            # window is another chance.
            log.exception("update.auto_failed")


async def maybe_update(updater: Updater, now: datetime) -> bool:
    """Start an automatic update if everything says yes. Whether one started.

    Yes means: switched on, a newer release known, this copy able to install it and
    restart, the quiet hour on the app's clock, no alert on its way out, and no attempt at
    this release yet today.
    """
    if not updater.install.can_update_automatically:
        return False
    repo = updater.repo
    prefs = await repo.settings.get()
    latest = await latest_version(repo)
    if not prefs.auto_update or not is_newer(latest):
        return False
    local = now.astimezone(ZoneInfo(prefs.timezone or updater.settings.timezone))
    if local.hour != QUIET_HOUR:
        return False
    if due := await repo.outbox.due_now(int(now.timestamp())):
        log.info("update.auto_waiting", notifications_due=due)
        return False
    attempt = f"{latest} {local.date().isoformat()}"
    if await repo.state.get(_AUTO_TRIED_KEY) == attempt:
        return False
    await repo.state.set(_AUTO_TRIED_KEY, attempt)
    await updater.start(automatic=True)
    return True


async def default_for_new_install(repo: Repo, install: Install) -> None:
    """Install updates by itself, unless switched off, on a new install that can.

    Like Syncthing and Ollama: a copy from the installers runs unattended, and most people
    never open the dashboard to click Update now. Only for a database that has never been
    set up, so nobody who had it off, or never chose, finds it switched on by an update.
    """
    if not install.can_update_automatically:
        return
    if await repo.state.get(_AUTO_DEFAULTED_KEY) is not None:
        return
    await repo.state.set(_AUTO_DEFAULTED_KEY, "1")
    prefs = await repo.settings.get()
    if prefs.onboarded or await repo.searches.all():
        return
    await repo.settings.update(auto_update=True)
    log.info("update.auto_on_for_new_install")
