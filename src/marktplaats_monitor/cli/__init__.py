"""Command line entry points: `marktplaats-monitor <command>`.

One module per group of commands (control, searches, destinations, admin), each with its
parsers, its commands and a `run` that dispatches among them.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from pydantic import ValidationError

from marktplaats_monitor import config, control, log
from marktplaats_monitor.cli import admin, destinations, lifecycle, searches
from marktplaats_monitor.cli.common import VersionAction
from marktplaats_monitor.config import Settings

_log = log.get_logger(__name__)

_GROUPS = (lifecycle, admin, searches, destinations)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="marktplaats-monitor",
        description="Watch Marktplaats, 2dehands and 2ememain searches and get an alert "
        "when something new matches.",
    )
    parser.add_argument(
        "--version",
        action=VersionAction,
        nargs=0,
        help="Print the version, and whether a newer one is out, then exit.",
    )
    # No command at all opens the dashboard, starting the app first if needed: the one
    # thing someone typing `marktplaats-monitor` after closing the browser tab wants.
    parser.set_defaults(no_browser=False, gui=False, windowless=False)
    sub = parser.add_subparsers(dest="command", metavar="command")
    sub.default = "open"
    for group in _GROUPS:
        group.add_parsers(sub)
    return parser


async def _run(args: argparse.Namespace) -> int:
    try:
        settings = Settings()
    except ValidationError as exc:
        print(config.explain(exc), file=sys.stderr)
        if args.windowless:
            control.show_message(config.explain(exc))
        return 2
    log.configure(level=settings.log_level, fmt=settings.log_format, timezone=settings.timezone)
    for warning in settings.warnings:
        _log.warning("config.not_used", problem=warning)
    if unknown := Settings.unknown_keys():
        _log.warning(
            "config.unknown_keys",
            keys=unknown,
            hint="no setting has these names, so they do nothing; check for typos or "
            "keys left over from an older version",
        )

    for group in _GROUPS:
        if args.command in group.COMMANDS:
            code: int = await group.run(settings, args)
            return code
    raise AssertionError(f"unhandled command {args.command!r}")


# The Windows icon and Startup shortcut run marktplaats-monitor under pythonw, which has no console.
# What it would print goes to this file instead, in the folder those shortcuts start in
# (the data folder), so a failure there leaves something to read.
WINDOWLESS_LOG = "marktplaats-monitor-icon.log"


def _windowless_output() -> TextIO:
    try:
        return open(WINDOWLESS_LOG, "w", encoding="utf-8")
    except OSError:
        return open(os.devnull, "w", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    windowless = sys.stdout is None or sys.stderr is None
    if windowless:
        output = _windowless_output()
        sys.stdout = sys.stdout or output
        sys.stderr = sys.stderr or output
    args = build_parser().parse_args(argv)
    args.windowless = windowless
    try:
        return asyncio.run(_run(args))
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        # The reader went away early, as `marktplaats-monitor export | head` does on purpose. The
        # rest of the output has nowhere to go; point stdout at nothing so the flush at
        # exit does not raise the same error again as a traceback.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return 0
    except Exception:
        if not windowless:
            raise
        # Nobody would ever see the traceback: write it down and say where.
        traceback.print_exc()
        sys.stderr.flush()
        control.show_message(
            "marktplaats-monitor ran into a problem and couldn't start. What went wrong is in "
            f"{Path(WINDOWLESS_LOG).resolve()}"
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
