"""Noticing that a newer release exists.

Once a day, one anonymous request to GitHub's public releases API, and the answer is stored
for the dashboard to show. Nothing is downloaded from here: installing a release is
update/runner.py's job, which only ever runs uv or pipx against PyPI, and only uses the
version found here to decide whether to. People who would rather it never asked can
switch it off in the dashboard's settings, unless they asked for automatic updates.
"""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from marktplaats_monitor import __version__
from marktplaats_monitor.db import Repo
from marktplaats_monitor.engine.update.detect import Install, how_to_update
from marktplaats_monitor.i18n import DEFAULT_LANGUAGE, t
from marktplaats_monitor.log import get_logger

log = get_logger(__name__)

RELEASES_URL = "https://api.github.com/repos/jasp-nerd/marktplaats-monitor/releases/latest"
CHECK_EVERY_S = 86_400

RELEASE_PAGE = "https://github.com/jasp-nerd/marktplaats-monitor/releases/tag/v{version}"

LATEST_KEY = "latest_version"
_CHECKED_KEY = "update_checked_at"
_ANNOUNCED_KEY = "update_announced"

_VERSION = re.compile(r"^v?(\d+(?:\.\d+)*)")


def _parts(version: str) -> tuple[int, ...] | None:
    match = _VERSION.match(version.strip())
    if match is None:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer(latest: str | None, current: str = __version__) -> bool:
    """Whether `latest` is a later release than `current`. Unparseable means no."""
    if latest is None:
        return False
    theirs, ours = _parts(latest), _parts(current)
    return theirs is not None and ours is not None and theirs > ours


async def latest_version(repo: Repo) -> str | None:
    """The newest release GitHub named, or None when it was never asked or the answer
    may be stale (both switches off: nothing asks any more)."""
    prefs = await repo.settings.get()
    if not (prefs.update_check or prefs.auto_update):
        return None
    return await repo.state.get(LATEST_KEY) or None


def release_notes_url(version: str) -> str:
    """The GitHub release page for a version: what changed, in the maintainer's words."""
    return RELEASE_PAGE.format(version=version.lstrip("v"))


async def check_for_update(repo: Repo, http: httpx.AsyncClient, *, now: int | None = None) -> None:
    """Ask GitHub for the latest release if the last answer is a day old and checks are on.

    Automatic updates count as asking: they install the release found here, so with the
    check switched off they waited for an answer that never came.
    """
    moment = now or int(time.time())
    prefs = await repo.settings.get()
    if not prefs.update_check and not prefs.auto_update:
        return
    last = await repo.state.get(_CHECKED_KEY)
    if last is not None and moment - int(last) < CHECK_EVERY_S:
        return
    # Recorded before asking, so a GitHub outage costs one request a day, not one an hour.
    await repo.state.set(_CHECKED_KEY, str(moment))
    try:
        response = await http.get(
            RELEASES_URL, headers={"Accept": "application/vnd.github+json"}, timeout=10.0
        )
    except httpx.HTTPError as exc:
        log.info("updates.check_failed", error=type(exc).__name__)
        return
    if response.is_error:
        # 404 until the first release is published; nothing to report either way.
        log.info("updates.check_failed", status=response.status_code)
        return
    try:
        release = response.json()
    except ValueError:
        log.info("updates.check_failed", error="response was not JSON")
        return
    tag = release.get("tag_name") if isinstance(release, dict) else None
    if isinstance(tag, str) and _parts(tag) is not None:
        await repo.state.set(LATEST_KEY, tag.lstrip("v"))
        if is_newer(tag):
            log.info("updates.available", current=__version__, latest=tag)


async def update_facts(repo: Repo, install: Install) -> dict[str, Any]:
    """This version, the newest one out, and how to get it: for `marktplaats-monitor
    --version`, `marktplaats-monitor status` and /api/health, so a script or an AI agent
    looking after the app can tell it is behind."""
    prefs = await repo.settings.get()
    latest = await latest_version(repo)
    available = is_newer(latest)
    return {
        "version": __version__,
        "latest_version": latest,
        "update_available": available,
        # Read by scripts and agents, so in one language whatever the dashboard's is.
        "how_to_update": how_to_update(install, auto_update=prefs.auto_update, language="en")
        if available
        else None,
    }


async def announce_new_version(
    repo: Repo, install: Install, notify: Callable[[str], Awaitable[None]]
) -> None:
    """A status alert, once per release, when a newer version than this one is out.

    Most people only ever see their alerts, so a banner in the dashboard alone left them
    on old versions for months.
    """
    latest = await latest_version(repo)
    if latest is None or not is_newer(latest):
        return
    if await repo.state.get(_ANNOUNCED_KEY) == latest:
        return
    await repo.state.set(_ANNOUNCED_KEY, latest)
    prefs = await repo.settings.get()
    language = prefs.language or DEFAULT_LANGUAGE
    how = how_to_update(install, auto_update=prefs.auto_update, language=language)
    await notify(
        t("update.out", language, version=latest, how=how, notes=release_notes_url(latest))
    )
