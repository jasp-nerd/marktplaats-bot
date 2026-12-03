"""Opening, starting and stopping the app, its log, its icon, and where to find it."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
import webbrowser

import segno

from marktplaats_monitor import control, instance, managed, network, shortcuts
from marktplaats_monitor.cli.common import Subparsers, open_repo
from marktplaats_monitor.config import Settings, in_container

COMMANDS = frozenset({"open", "start", "stop", "restart", "logs", "address", "shortcuts"})


def add_parsers(sub: Subparsers[argparse.ArgumentParser]) -> None:
    """Opening, starting and stopping, and where to find the dashboard."""
    opener = sub.add_parser(
        "open",
        help="Open the dashboard, starting marktplaats-monitor first if it isn't running. What "
        "`marktplaats-monitor` on its own does, and what the app icon runs.",
    )
    opener.add_argument(
        "--no-browser", action="store_true", help="Print the address instead of opening it."
    )
    opener.add_argument("--gui", action="store_true", help=argparse.SUPPRESS)
    starter = sub.add_parser(
        "start", help="Start marktplaats-monitor in the background if it isn't running."
    )
    # What the Windows Startup shortcut runs: see control.start_at_login.
    starter.add_argument("--login", action="store_true", help=argparse.SUPPRESS)
    sub.add_parser(
        "stop",
        help="Stop marktplaats-monitor. It stays stopped, even at the next login, until started.",
    )
    sub.add_parser("restart", help="Stop marktplaats-monitor and start it again.")
    logs = sub.add_parser("logs", help="Show the end of marktplaats-monitor's log.")
    logs.add_argument("-n", "--lines", type=int, default=40, help="How many lines (default 40).")
    logs.add_argument("-f", "--follow", action="store_true", help="Keep showing new lines.")
    shortcuts_ = sub.add_parser(
        "shortcuts",
        help="Make the marktplaats-monitor icon in Applications, the Start menu or the apps menu "
        "(the installers do this).",
    )
    shortcuts_.add_argument("--remove", action="store_true", help="Take the icon away again.")
    address = sub.add_parser(
        "address",
        help="Show where to open the dashboard, with a QR code for your phone when other "
        "devices on your network may connect.",
    )
    address.add_argument(
        "--allow-network",
        action="store_true",
        help="Let other devices on your network open the dashboard (sets a password if "
        "there is none, and prints it).",
    )


async def run(settings: Settings, args: argparse.Namespace) -> int:
    match args.command:
        case "address":
            return await _cmd_address(settings, allow_network=args.allow_network)
        case "shortcuts":
            return _cmd_shortcuts(settings, remove=args.remove)
        case _:
            return _cmd_control(settings, args)


_DOCKER = {
    "open": "Inside a container: open http://<this computer's address>:8090 in a browser.",
    "start": "In Docker, start it with: docker compose up -d",
    "stop": "In Docker, stop it with: docker compose stop",
    "restart": "In Docker, restart it with: docker compose restart",
    "logs": "In Docker, see the log with: docker compose logs -f",
}


def _cmd_control(settings: Settings, args: argparse.Namespace) -> int:
    command: str = args.command
    if in_container() and command != "logs":
        print(_DOCKER[command])
        return 0 if command == "open" else 2
    try:
        match command:
            case "open":
                return _open(settings, browser=not args.no_browser, gui=args.gui)
            case "start" if args.login:
                control.start_at_login(settings)
            case "start":
                running = control.start(settings)
                print(f"marktplaats-monitor is running. Dashboard: {running.url}")
            case "stop":
                if control.stop(settings):
                    print("marktplaats-monitor has stopped. No alerts until you start it again.")
                else:
                    print("marktplaats-monitor wasn't running.")
                print("Start it again with: marktplaats-monitor")
            case "restart":
                control.stop(settings)
                running = control.start(settings)
                print(f"marktplaats-monitor is running again. Dashboard: {running.url}")
            case _:
                return _logs(settings, lines=args.lines, follow=args.follow)
    except control.ControlError as exc:
        print(str(exc), file=sys.stderr)
        if args.windowless:
            control.show_message(str(exc))
        return 1
    return 0


def _open(settings: Settings, *, browser: bool, gui: bool) -> int:
    """The dashboard, starting marktplaats-monitor first if needed. `gui` is the app icon, which has
    no terminal: problems show as a dialog instead."""
    try:
        was_running = instance.running(settings) is not None
        if not was_running:
            print("Starting marktplaats-monitor…")
            if gui:
                control.notify("Starting marktplaats-monitor…", "Your dashboard opens in a moment.")
        running = control.start(settings)
    except control.ControlError as exc:
        if gui:
            control.show_message(str(exc))
        print(str(exc), file=sys.stderr)
        return 1
    if not settings.web_enabled:
        print(
            "marktplaats-monitor is running. Its dashboard is switched off "
            "(MARKTPLAATS_MONITOR_WEB_ENABLED)."
        )
        return 0
    if browser and control.can_open_browser():
        webbrowser.open(running.url)
        print(f"Opened the dashboard: {running.url}")
    else:
        print(f"marktplaats-monitor is running. Dashboard: {running.url}")
        if os.environ.get("SSH_CONNECTION"):
            print(
                "On another computer, open it through SSH with:\n"
                f"  ssh -L {running.port}:localhost:{running.port} <you>@<this computer>\n"
                "or let devices on your network open it:\n"
                "  marktplaats-monitor address --allow-network"
            )
    if not was_running:
        print(_keeps_running_hint(settings))
    return 0


def _keeps_running_hint(settings: Settings) -> str:
    if control.installed_service(settings):
        return "It keeps running in the background, and starts by itself when you log in."
    return (
        "It keeps running in the background until you stop it (marktplaats-monitor stop) "
        "or restart "
        "the computer."
    )


def _logs(settings: Settings, *, lines: int, follow: bool) -> int:
    path = instance.log_file(settings)
    if in_container():
        print(_DOCKER["logs"])
        return 0
    if not path.exists() and control.installed_service(settings) is control.Service.SYSTEMD:
        # The systemd service writes to the journal rather than to a file.
        command = ["journalctl", "--user", "-u", control.SYSTEMD_UNIT, "-n", str(lines)]
        return subprocess.call([*command, "-f"] if follow else command)
    if not path.exists():
        print(
            "There is no log file yet. Started with `marktplaats-monitor run`, it writes to "
            "the window it runs in."
        )
        return 0
    with path.open(encoding="utf-8", errors="replace") as handle:
        tail = handle.readlines()[-lines:]
        sys.stdout.writelines(tail)
        sys.stdout.flush()
        while follow:
            line = handle.readline()
            if line:
                sys.stdout.write(line)
                sys.stdout.flush()
            else:
                time.sleep(0.5)
    return 0


async def _cmd_address(settings: Settings, *, allow_network: bool) -> int:
    """Where to open the dashboard: this computer, and other devices when allowed."""
    from marktplaats_monitor.web import security  # noqa: PLC0415 - loads FastAPI, which most commands skip

    local = f"http://localhost:{settings.web_port}"
    if in_container():
        print(
            "In Docker, open it at http://<this computer's address>:<the published port>, "
            "the address you use for anything else on this machine."
        )
        return 0
    async with open_repo(settings) as repo:
        if allow_network:
            if managed.web_host_from_env(settings):
                print(
                    "MARKTPLAATS_MONITOR_WEB_HOST is set, so it decides who can connect. "
                    "Change it there."
                )
                return 2
            if not await security.password_required(settings, repo):
                password = security.suggest_password()
                await security.set_password(repo, password)
                print(f"The dashboard now has a password:\n\n  {password}\n")
                print("Write it down. Change it any time in Settings, Password.\n")
            await managed.set_phone_access(repo, True)
        host = await managed.web_host(settings, repo)
    if allow_network and instance.running(settings):
        print("Restarting marktplaats-monitor so other devices can connect…")
        try:
            control.stop(settings)
            control.start(settings)
        except control.ControlError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(f"On this computer:  {local}")
    if host in {"127.0.0.1", "localhost", "::1"}:
        print(
            "\nOnly this computer can open it. To open it from your phone or another "
            "computer on your Wi-Fi too, run:\n  marktplaats-monitor address --allow-network"
        )
        return 0
    addresses = [f"http://{ip}:{settings.web_port}" for ip in network.lan_addresses()]
    name = network.local_name()
    if name:
        print(f"On your network:   http://{name}:{settings.web_port}")
    for address in addresses:
        print(f"                   {address}")
    if addresses:
        print("\nScan this with your phone's camera (on the same Wi-Fi):\n")
        segno.make(addresses[0]).terminal(compact=True)
    else:
        print("\nThis computer isn't connected to a network a phone could reach.")
    return 0


def _cmd_shortcuts(settings: Settings, *, remove: bool) -> int:
    if in_container():
        print("Inside a container there is no desktop to put an icon on.")
        return 2
    try:
        paths = shortcuts.remove(settings) if remove else shortcuts.make(settings)
    except OSError as exc:
        print(
            f"Couldn't {'remove' if remove else 'make'} the marktplaats-monitor icon: {exc}",
            file=sys.stderr,
        )
        return 1
    for path in paths:
        print(f"{'Removed' if remove else 'Made'} {path}")
    return 0
