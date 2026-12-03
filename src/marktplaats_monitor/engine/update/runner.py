"""Installing a newer release from the dashboard, and restarting into it.

update/releases.py notices that a release exists; this module installs it, but only where that is
safe and where the job can be finished:

* The copy was installed with `uv tool` or pipx, so one fixed command upgrades it in
  place from PyPI: the same command a person would type, from the same place the first
  install came from. The release's version, read from GitHub, only decides whether to
  run that command and what to call the result; it never becomes part of the command.
  A Docker container is replaced, never patched (whatever it changed inside itself is
  gone at its next recreate), and a source checkout belongs to whoever checked it out,
  so those two only get told the command to run.
* Something starts the app again when it exits: the LaunchAgent, systemd unit or Windows
  launcher written by the installers, which say so in MARKTPLAATS_MONITOR_SUPERVISED. Then the
  app exits with RESTART_EXIT_CODE after the upgrade and comes back as the new version.
  Without one the upgrade still runs and the page says how to restart.

Windows is the exception to "upgrade in place": a running program's files are locked
there, so the app cannot replace them. It exits instead, and the installer's launcher
runs the upgrade while nothing is running, then starts it again.

Before every such exit a note goes into the state table. The next start reads it to say whether
the new version arrived, and for an automatic update tells the status destinations.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from marktplaats_monitor import __version__
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Repo
from marktplaats_monitor.engine.update.detect import PACKAGE, Install, InstallKind, detect
from marktplaats_monitor.engine.update.releases import is_newer, latest_version, release_notes_url
from marktplaats_monitor.log import get_logger

log = get_logger(__name__)

# EX_TEMPFAIL from sysexits.h: "try again". The installers' services start the app again
# after any exit, and the Windows launcher reads this code as "upgrade, then start again".
RESTART_EXIT_CODE = 75
# How someone restarts a copy nothing restarts for them.
RESTART_COMMAND = f"{PACKAGE} run"

# uv and pipx finish in seconds; this bounds a download that hangs.
COMMAND_TIMEOUT_S = 300.0
# Long enough for an open dashboard to read "restarting" before the server goes away.
RESTART_GRACE_S = 1.5

PENDING_KEY = "update_pending"
_RESULT_KEY = "update_last_result"

# Lines of upgrade output kept for the dashboard.
_OUTPUT_LINES = 60


class Phase(StrEnum):
    IDLE = "idle"
    UPGRADING = "upgrading"
    # Installed; the process is about to exit so its supervisor starts the new version.
    RESTARTING = "restarting"
    # Installed, but nothing will restart it: the person has to.
    INSTALLED = "installed"
    FAILED = "failed"


class UpdateRefusedError(Exception):
    """Why an update cannot start, in words for the person who asked."""


@dataclass(frozen=True, slots=True)
class Outcome:
    ok: bool
    message: str
    at: int

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "message": self.message, "at": self.at}


async def last_outcome(repo: Repo) -> Outcome | None:
    raw = await repo.state.get(_RESULT_KEY)
    try:
        saved = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        return None
    if not isinstance(saved, dict):
        return None
    return Outcome(
        ok=bool(saved.get("ok")), message=str(saved.get("message", "")), at=int(saved.get("at", 0))
    )


async def _record(repo: Repo, ok: bool, message: str) -> None:
    outcome = Outcome(ok=ok, message=message, at=int(time.time()))
    await repo.state.set(_RESULT_KEY, json.dumps(outcome.as_dict()))
    log.info("update.finished", ok=ok, message=message)


class Updater:
    """One update at a time, its progress for the dashboard, and the restart after it.

    Shared by the dashboard's button and the automatic updates, so the two can never run
    an upgrade at the same time.
    """

    def __init__(
        self,
        settings: Settings,
        repo: Repo,
        stop: asyncio.Event,
        install: Install | None = None,
        *,
        command_timeout_s: float = COMMAND_TIMEOUT_S,
        restart_grace_s: float = RESTART_GRACE_S,
    ) -> None:
        self.settings = settings
        self.repo = repo
        self._stop = stop
        self.install = install or detect(settings)
        self._command_timeout_s = command_timeout_s
        self._restart_grace_s = restart_grace_s
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._phase = Phase.IDLE
        self._message = ""
        self._target: str | None = None
        self._output: deque[str] = deque(maxlen=_OUTPUT_LINES)
        # Tells an open dashboard that the process it polls is a new one.
        self.boot = secrets.token_hex(6)
        self.restart_requested = False

    @property
    def phase(self) -> Phase:
        return self._phase

    @property
    def target(self) -> str | None:
        return self._target

    def status(self) -> dict[str, Any]:
        return {
            "phase": self._phase.value,
            "target": self._target,
            "message": self._message,
            "output": list(self._output),
            "running": __version__,
            "boot": self.boot,
        }

    async def start(self, *, automatic: bool = False) -> None:
        """Begin installing the latest release in the background.

        Raises UpdateRefusedError when this copy cannot update itself, an update is already
        under way, or there is nothing newer to install.
        """
        if not self.install.can_upgrade:
            raise UpdateRefusedError(
                f"This copy can't update itself. To update it, run: {self.install.manual_command}"
            )
        latest = await latest_version(self.repo)
        # From here to create_task nothing awaits, so two clicks cannot both get through.
        if self._phase in {Phase.UPGRADING, Phase.RESTARTING, Phase.INSTALLED}:
            raise UpdateRefusedError("An update is already under way.")
        # latest_version only ever comes from GitHub's latest release, so this is also the
        # check that the version is a real release.
        target = latest
        if target is None or not is_newer(target):
            raise UpdateRefusedError("There's no newer release to install.")
        self._phase, self._target = Phase.UPGRADING, target
        self._message = f"Installing version {target}…"
        self._output.clear()
        log.info("update.started", current=__version__, target=target, automatic=automatic)
        self._task = asyncio.create_task(self._run(target, automatic), name="update")

    async def settle(self) -> None:
        """Wait for an update in progress, so shutting down never cuts an install short."""
        if self._task is not None and not self._task.done():
            await asyncio.wait({self._task})

    async def _run(self, target: str, automatic: bool) -> None:
        try:
            async with self._lock:
                await self._install(target, automatic)
        except Exception as exc:
            # Whatever broke, the page must not say "installing" forever.
            log.exception("update.crashed", error=str(exc))
            self._phase = Phase.FAILED
            self._message = (
                f"The update stopped unexpectedly ({type(exc).__name__}). "
                f"marktplaats-monitor keeps running version {__version__}."
            )

    async def _install(self, target: str, automatic: bool) -> None:
        if self.install.upgrades_from_launcher:
            await self._restart(
                target,
                automatic,
                f"Closing so version {target} can install. This page reloads when "
                "marktplaats-monitor is back, in about a minute.",
            )
            return
        try:
            installed = await self._upgrade()
        except UpdateRefusedError as exc:
            self._phase, self._message = Phase.FAILED, str(exc)
            await _record(self.repo, False, self._message)
            return
        if self.install.restarts_itself:
            # The next start records how it went, from the note this leaves.
            await self._restart(
                installed, automatic, f"Updated to version {installed}, restarting…"
            )
        else:
            await _record(
                self.repo, True, f"Installed version {installed}; it starts at the next restart."
            )
            self._phase = Phase.INSTALLED
            self._message = (
                f"Version {installed} is installed. To start using it, restart "
                "marktplaats-monitor: stop it (Ctrl+C in its window, or "
                'pkill -f "marktplaats-monitor run" if it runs in the background), then start '
                f"it with: {RESTART_COMMAND}"
            )

    async def _upgrade(self) -> str:
        """Run uv or pipx; the newly installed version, or UpdateRefusedError saying why not."""
        still = f"marktplaats-monitor keeps running version {__version__}."
        env = {**os.environ, **self.install.tool_env, "NO_COLOR": "1"}
        try:
            code = await self._command(self.install.upgrade_command(), env)
        except TimeoutError:
            raise UpdateRefusedError(
                f"The update took longer than {int(self._command_timeout_s / 60)} minutes and "
                f"was stopped. {still}"
            ) from None
        except (OSError, RuntimeError) as exc:
            raise UpdateRefusedError(f"The update couldn't start ({exc}). {still}") from None
        if code != 0:
            tool = "pipx" if self.install.kind is InstallKind.PIPX else "uv"
            raise UpdateRefusedError(
                f"The update didn't install: {tool} stopped with an error (code {code}). "
                f"What it said is below. {still}"
            )
        installed = await self._installed_version()
        if installed is None or not is_newer(installed):
            raise UpdateRefusedError(
                "Nothing newer was installed. A new release can take a few minutes to reach "
                f"the package index; try again later. {still}"
            )
        return installed

    async def _command(self, argv: list[str], env: Mapping[str, str]) -> int:
        """Run a command, collecting what it prints line by line for the dashboard."""
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=dict(env),
        )
        stream = process.stdout
        assert stream is not None  # asked for a pipe above

        async def collect() -> int:
            async for line in stream:
                if text := line.decode(errors="replace").rstrip():
                    self._output.append(text)
            return await process.wait()

        try:
            return await asyncio.wait_for(collect(), timeout=self._command_timeout_s)
        except TimeoutError:
            process.kill()
            # Reads the pipe to its end, so it is closed and not left to the garbage
            # collector; bounded, because a child of the command could hold it open.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(process.communicate(), timeout=5)
            raise

    async def _installed_version(self) -> str | None:
        """The version now on disk, asked of a fresh interpreter: this one has the old
        version's metadata loaded."""
        process = await asyncio.create_subprocess_exec(
            self.install.python,
            "-I",
            "-c",
            f"from importlib.metadata import version; print(version({PACKAGE!r}))",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            out, _ = await asyncio.wait_for(process.communicate(), timeout=30)
        except TimeoutError:
            process.kill()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(process.communicate(), timeout=5)
            return None
        version = out.decode(errors="replace").strip()
        return version if process.returncode == 0 and version else None

    async def _restart(self, version: str, automatic: bool, message: str) -> None:
        """Leave a note for the next start, then shut down for the supervisor to restart."""
        note = {"from": __version__, "to": version, "automatic": automatic, "at": int(time.time())}
        await self.repo.state.set(PENDING_KEY, json.dumps(note))
        self._phase, self._message = Phase.RESTARTING, message
        log.info("update.restarting", current=__version__, target=version)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=self._restart_grace_s)
        self.restart_requested = True
        self._stop.set()


async def finish_pending(repo: Repo, announce: Callable[[str], Awaitable[None]]) -> None:
    """At startup: say how the update that restarted the app went.

    The note was left just before the previous process exited. If this process is newer
    than the one that left it, the update arrived.
    """
    raw = await repo.state.get(PENDING_KEY)
    if not raw:
        return
    await repo.state.set(PENDING_KEY, "")
    try:
        note = json.loads(raw)
        before, wanted, automatic = str(note["from"]), str(note["to"]), bool(note["automatic"])
    except (json.JSONDecodeError, KeyError, TypeError):
        log.warning("update.bad_note")
        return
    if not is_newer(__version__, before):
        await _record(
            repo,
            False,
            f"Version {wanted} didn't install, so this is still version {__version__}. "
            "The log file says why.",
        )
        return
    await _record(repo, True, f"Updated from {before} to {__version__}.")
    if automatic:
        await announce(
            f"marktplaats-monitor updated itself to version {__version__}. "
            f"What's new: {release_notes_url(__version__)}"
        )
