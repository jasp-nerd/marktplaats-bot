"""Starting everything up and shutting it down cleanly.

One process, one event loop, one SQLite file. The scheduler runs the searches, the
dispatcher sends what they found, the watcher follows single listings and sellers, the
watchdog and the heartbeat say when something stops working, and optionally the AI, the
web UI and the Telegram bot run beside them. Searches added or edited elsewhere (the
dashboard, the CLI, the bot) are picked up by the scheduler within seconds.

Shutdown matters more than it sounds. Docker sends SIGTERM and waits about ten seconds
before killing the process; a loop sitting in a sixty-second sleep will be killed mid-send
every single time. So nothing here sleeps: everything waits on a stop event with a
timeout, which comes back the instant a signal arrives.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import signal
import sqlite3
import subprocess
import sys
import webbrowser
from collections.abc import Awaitable, Callable

import httpx

from marktplaats_monitor import control, instance, shortcuts
from marktplaats_monitor.ai.hub import AiHub
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Database, Repo, apply_pending
from marktplaats_monitor.deliver.dispatcher import Dispatcher
from marktplaats_monitor.engine import awake, wakeups
from marktplaats_monitor.engine.ai import AiJudge, AiRunner
from marktplaats_monitor.engine.health import Heartbeat
from marktplaats_monitor.engine.market import build_client
from marktplaats_monitor.engine.pacing import Pacer
from marktplaats_monitor.engine.poller import Poller
from marktplaats_monitor.engine.scheduler import Scheduler
from marktplaats_monitor.engine.update import releases, runner, schedule
from marktplaats_monitor.engine.update.detect import Install, InstallKind, detect
from marktplaats_monitor.engine.watchdog import Watchdog
from marktplaats_monitor.engine.watcher import Watcher
from marktplaats_monitor.i18n import DEFAULT_LANGUAGE
from marktplaats_monitor.log import get_logger
from marktplaats_monitor.marktplaats.client import MarktplaatsClient
from marktplaats_monitor.marktplaats.transport import Transport
from marktplaats_monitor.telemetry.service import Telemetry, asyncio_errors

log = get_logger(__name__)

# How often to look whether someone asked marktplaats-monitor to stop (Settings, `stop`).
STOP_CHECK_INTERVAL_S = 1.0

# Housekeeping: prune old listings and logs, check for a newer release.
HOUSEKEEPING_INTERVAL_S = 3600.0
# Once a day the database is tidied (PRAGMA optimize, WAL checkpoint).
OPTIMIZE_EVERY_S = 86_400.0

# How long `run --open` waits for the dashboard to start listening.
_OPEN_BROWSER_WAIT_S = 20.0


class Application:
    """The whole running system."""

    def __init__(
        self,
        settings: Settings,
        *,
        open_browser: bool = False,
        install: Install | None = None,
        client: MarktplaatsClient | None = None,
        ai_judge: AiJudge | None = None,
    ) -> None:
        self._settings = settings
        # How this copy was installed; worked out at startup unless a test says.
        self._install = install
        self._client = client
        self._ai_judge = ai_judge
        self._open_browser = open_browser
        self._stop = asyncio.Event()
        # Set whenever something was queued for sending, so the dispatcher wakes at once.
        self._work_available = asyncio.Event()
        # Set by engine/wakeups.py when the computer woke up or changed networks.
        self._woke = asyncio.Event()
        # Set by the dashboard when the Telegram bot's token is added, replaced or removed.
        self._telegram_token_changed = asyncio.Event()
        # Set by anything that changed the searches, so the scheduler re-reads them now.
        self.searches_changed = asyncio.Event()
        # Built in `run` once the database is open; the dashboard and bot reach AI through it.
        self.ai: AiHub

    def request_stop(self) -> None:
        self._stop.set()

    async def run(self) -> int:
        """Run until stopped. The exit code: RESTART_EXIT_CODE after an update."""
        settings = self._settings
        async with Database(settings.db_path) as db:
            await apply_pending(db)
            repo = Repo(db, keep_raw=settings.keep_raw_json)
            transport: Transport | None = None
            if self._client is None:
                self._client, transport = build_client(settings)
            # For the health check ping, the daily update check and usage statistics,
            # never for Marktplaats.
            http = httpx.AsyncClient(timeout=10.0)
            # The AI's own client: a model or a local runtime can take a minute to answer.
            ai_http = httpx.AsyncClient(timeout=120.0)
            self.ai = AiHub(repo, ai_http)
            await self.ai.load()
            updater = runner.Updater(settings, repo, self._stop, self._install)
            usage = Telemetry(settings, repo, self._stop, http, updater.install)
            try:
                await self._starting(repo, updater)
                await self._run_tasks(repo, http, updater, usage, self._client)
                # A shutdown halfway through an upgrade would leave it half installed.
                await updater.settle()
            finally:
                # Outside the task group, so a crash that ended it is still reported.
                await usage.shutdown()
                await http.aclose()
                await ai_http.aclose()
                if transport is not None:
                    await transport.aclose()

        if updater.restart_requested:
            log.info("app.stopped", restarting_for="update")
            return runner.RESTART_EXIT_CODE
        log.info("app.stopped")
        return 0

    async def _run_tasks(
        self,
        repo: Repo,
        http: httpx.AsyncClient,
        updater: runner.Updater,
        usage: Telemetry,
        client: MarktplaatsClient,
    ) -> None:
        settings = self._settings
        pacer = Pacer(settings.max_requests_per_s, settings.detail_requests_per_s)
        # The hub answers None while no AI is connected, so the runner always runs; a test
        # can hand in its own judge instead.
        ai = AiRunner(
            repo=repo,
            judge=self._ai_judge or self.ai,
            client=client,
            pacer=pacer,
            work_available=self._work_available,
        )
        poller = Poller(
            repo=repo,
            client=client,
            pacer=pacer,
            default_timezone=settings.timezone,
            ai=ai,
            sample_first_run=settings.first_run_mode == "newest",
        )
        scheduler = Scheduler(
            repo=repo,
            poller=poller,
            pacer=pacer,
            requests_per_s=settings.max_requests_per_s,
            changed=self.searches_changed,
            woke=self._woke,
        )
        dispatcher = Dispatcher(
            repo=repo,
            settings=settings,
            stop=self._stop,
            work_available=self._work_available,
            ai=self.ai,
        )
        watchdog = Watchdog(
            repo=repo,
            stale_cycles=settings.watchdog_stale_cycles,
            announce=dispatcher.notify_status,
        )
        watcher = Watcher(
            repo=repo, client=client, pacer=pacer, work_available=self._work_available
        )
        try:
            async with asyncio.TaskGroup() as tg:
                tg.create_task(scheduler.run(self._stop), name="scheduler")
                tg.create_task(dispatcher.run(), name="dispatcher")
                tg.create_task(watcher.run(self._stop), name="watcher")
                tg.create_task(watchdog.run(self._stop), name="watchdog")
                tg.create_task(Heartbeat(repo, http=http).run(self._stop), name="heartbeat")
                tg.create_task(ai.run(self._stop), name="ai")
                self._start_chores(tg, repo, http, updater=updater, dispatcher=dispatcher)
                tg.create_task(usage.run(), name="telemetry")
                tg.create_task(self._run_telegram_bot(repo, client), name="telegram-bot")
                if settings.web_enabled:
                    tg.create_task(self._run_web(repo, client, updater), name="web")
                    if self._open_browser:
                        tg.create_task(self._open_dashboard(), name="open-browser")
        except* Exception as group:
            for error in group.exceptions:
                log.exception("app.task_failed", error=str(error))
            raise

    def _start_chores(
        self,
        tg: asyncio.TaskGroup,
        repo: Repo,
        http: httpx.AsyncClient,
        *,
        updater: runner.Updater,
        dispatcher: Dispatcher,
    ) -> None:
        """The background jobs that are not about searches or alerts."""
        tg.create_task(wakeups.watch(self._stop, self._woke), name="wakeups")
        tg.create_task(
            self._housekeeping(repo, http, updater.install, dispatcher.notify_status),
            name="housekeeping",
        )
        tg.create_task(schedule.run_automatically(updater, self._stop), name="auto-update")
        tg.create_task(self._report_update(repo, dispatcher), name="update-report")
        tg.create_task(self._watch_for_stop(), name="stop-request")
        tg.create_task(awake.keep(repo, self._settings, self._stop), name="keep-awake")

    async def _watch_for_stop(self) -> None:
        """Shut down cleanly when someone stops marktplaats-monitor on purpose (instance.py)."""
        while not self._stop.is_set():
            if instance.is_stopped(self._settings):
                log.info("app.stop_requested")
                self._stop.set()
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=STOP_CHECK_INTERVAL_S)

    # --- Background chores ---------------------------------------------------------

    async def _housekeeping(
        self,
        repo: Repo,
        http: httpx.AsyncClient,
        install: Install,
        notify: Callable[[str], Awaitable[None]],
    ) -> None:
        last_optimized = asyncio.get_running_loop().time()
        while not self._stop.is_set():
            try:
                pruned = await repo.housekeeping.prune(
                    retention_days=self._settings.item_retention_days
                )
                log.debug("housekeeping.pruned", **dataclasses.asdict(pruned))
                if asyncio.get_running_loop().time() - last_optimized > OPTIMIZE_EVERY_S:
                    await repo.housekeeping.optimize()
                    last_optimized = asyncio.get_running_loop().time()
                # Offline mode is offline: no call to GitHub either.
                if self._settings.fetch_mode == "live":
                    await releases.check_for_update(repo, http)
                    await releases.announce_new_version(repo, install, notify)
            except sqlite3.OperationalError as exc:
                # A locked database; the next pass an hour from now will catch up.
                log.warning("housekeeping.db_unavailable", error=str(exc))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=HOUSEKEEPING_INTERVAL_S)

    async def _report_update(self, repo: Repo, dispatcher: Dispatcher) -> None:
        """Say how the update that restarted the app went (runner.finish_pending)."""
        try:
            language = (await repo.settings.get()).language or DEFAULT_LANGUAGE
            await runner.finish_pending(repo, dispatcher.notify_status, language)
        except sqlite3.OperationalError as exc:
            # A locked database: the note stays, and the next start reports it instead.
            log.warning("update.report_failed", error=str(exc))

    async def _run_telegram_bot(self, repo: Repo, client: MarktplaatsClient) -> None:
        from marktplaats_monitor.botctl import keep_running  # noqa: PLC0415

        await keep_running(
            self._settings,
            repo,
            stop=self._stop,
            token_changed=self._telegram_token_changed,
            ai=self.ai,
            market=client,
            searches_changed=self.searches_changed,
            work_available=self._work_available,
        )

    async def _run_web(
        self, repo: Repo, client: MarktplaatsClient, updater: runner.Updater
    ) -> None:
        # Imported here so CLI commands that never serve the dashboard skip loading FastAPI.
        from marktplaats_monitor.web.server import serve  # noqa: PLC0415

        try:
            await serve(
                self._settings,
                repo,
                self._stop,
                client=client,
                updater=updater,
                telegram_token_changed=self._telegram_token_changed,
                ai=self.ai,
                searches_changed=self.searches_changed,
            )
        except Exception:
            log.exception("web.failed")

    async def _open_dashboard(self) -> None:
        """Open the dashboard in a browser once it is listening (`run --open`)."""
        url = self._settings.dashboard_url
        if url is None:  # pragma: no cover - only scheduled while the web UI is on
            return
        host = (
            "127.0.0.1" if self._settings.web_host in {"0.0.0.0", "::"} else self._settings.web_host
        )
        deadline = asyncio.get_running_loop().time() + _OPEN_BROWSER_WAIT_S
        while not self._stop.is_set() and asyncio.get_running_loop().time() < deadline:
            try:
                _, writer = await asyncio.wait_for(
                    asyncio.open_connection(host, self._settings.web_port), timeout=1.0
                )
            except (OSError, TimeoutError):
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=0.25)
                continue
            writer.close()
            await writer.wait_closed()
            # webbrowser can block while it launches a process, so it gets a thread.
            await asyncio.to_thread(webbrowser.open, url)
            log.info("web.opened", url=url)
            return
        log.warning("web.open_timed_out", url=url)

    # --- Starting and signals --------------------------------------------------------

    async def _starting(self, repo: Repo, updater: runner.Updater) -> None:
        settings = self._settings
        await schedule.default_for_new_install(repo, updater.install)
        self._install_signal_handlers()
        log.info(
            "app.starting",
            db=str(settings.db_path),
            fetch_mode=settings.fetch_mode,
            web=settings.web_enabled,
            install=updater.install.kind.value,
            supervisor=settings.supervised,
            requests_per_s=settings.max_requests_per_s,
        )

    def _install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        # And errors in tasks nobody awaited, for the error reports.
        loop.set_exception_handler(asyncio_errors)
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, self._on_signal, sig)

    def _on_signal(self, sig: signal.Signals) -> None:
        log.info("app.signal", signal=sig.name)
        self._stop.set()


def _make_icon(settings: Settings) -> None:
    """Under the installers' service, make sure there is an icon to open the app with:
    copies that updated themselves from before icons existed get theirs this way."""
    if not settings.supervised or settings.fetch_mode != "live":
        return
    if detect(settings).kind is InstallKind.SOURCE:
        return
    try:
        if shortcuts.ensure(settings):
            log.info("app.icon_made")
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("app.icon_failed", error=str(exc))


async def run(settings: Settings, *, open_browser: bool = False) -> int:
    """`marktplaats-monitor run`: one copy per database, and stopped stays stopped.

    A background service starting it at login while someone had stopped it exits at once
    with 0, which none of the services restart from. Started by hand, it runs anyway: that
    is someone asking for it.
    """
    if settings.supervised and instance.is_stopped(settings):
        log.info("app.stopped_on_purpose", hint="open marktplaats-monitor to start it again")
        control.leave_stopped(settings)
        return 0
    try:
        with instance.Instance(settings):
            # Only the copy that actually runs clears a stop: a second `run` refused below
            # must not cancel one that is on its way.
            instance.clear_stopped(settings)
            _make_icon(settings)
            return await Application(settings, open_browser=open_browser).run()
    except instance.AlreadyRunningError as exc:
        url = exc.running.url if exc.running else f"http://localhost:{settings.web_port}"
        log.warning("app.already_running", url=url)
        print(
            f"marktplaats-monitor is already running, at {url}. "
            "To open it, type: marktplaats-monitor",
            file=sys.stderr,
        )
        # A service that finds a copy started by hand has nothing to retry.
        return 0 if settings.supervised else 1
