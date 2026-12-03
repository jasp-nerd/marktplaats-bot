"""Places alerts go, from the command line, and pairing a Telegram chat."""

from __future__ import annotations

import argparse
import sys
from typing import Any

import httpx

from marktplaats_monitor import managed, validation
from marktplaats_monitor.cli.common import Subparsers, open_repo
from marktplaats_monitor.config import Settings

COMMANDS = frozenset({"destination", "destinations", "pair-telegram"})


def add_parsers(sub: Subparsers[argparse.ArgumentParser]) -> None:
    destination = sub.add_parser("destination", help="Add somewhere to send notifications.")
    destination.add_argument("kind", choices=["telegram", "discord", "ntfy", "webhook", "apprise"])
    destination.add_argument(
        "target",
        help="Telegram chat id, Discord webhook link, ntfy topic or topic URL, your "
        "endpoint's URL, or an Apprise address (as Apprise writes it).",
    )
    destination.add_argument("--name", default="", help="What to call it.")
    destination.add_argument(
        "--status",
        action="store_true",
        default=None,
        help="Also send status notices here (stale searches, a site that keeps failing, "
        "updates). The first destination gets them without asking.",
    )
    sub.add_parser("destinations", help="List destinations.")
    pair = sub.add_parser(
        "pair-telegram",
        help="Print a link that connects a Telegram chat without hunting for its chat id.",
    )
    pair.add_argument(
        "--name", default=None, help="What to call it. Without one it is named after the chat."
    )
    pair.add_argument("--bot-username", default="", help="Your bot's @username, without the @.")


async def run(settings: Settings, args: argparse.Namespace) -> int:
    match args.command:
        case "destination":
            return await _cmd_destination(settings, args)
        case "destinations":
            return await _cmd_destinations(settings)
        case _:
            return await _cmd_pair_telegram(settings, args)


def _destination_config(kind: str, target: str) -> dict[str, Any]:
    """What a destination stores, checked the way the dashboard checks it: the two must
    never disagree about what works."""
    from marktplaats_monitor.web import destinations as destination_forms  # noqa: PLC0415

    match kind:
        case "discord":
            return {"url": destination_forms.discord_url(target)}
        case "telegram":
            if not target.strip().lstrip("-").isdigit():
                raise validation.InvalidInputError(
                    "target",
                    "A Telegram chat id is a number, like 123456789 or -1001234567890. "
                    "Or skip it: marktplaats-monitor pair-telegram prints a link that "
                    "connects a chat.",
                )
            return {"chat_id": target.strip()}
        case "ntfy":
            return destination_forms.ntfy_config(target)
        case "webhook":
            if not target.strip().startswith(("https://", "http://")):
                raise validation.InvalidInputError(
                    "target", "The address must start with https://."
                )
            return {"url": target.strip()}
        case _:
            return {"urls": [target.strip()]}


async def _cmd_destination(settings: Settings, args: argparse.Namespace) -> int:
    try:
        config = _destination_config(args.kind, args.target)
        from marktplaats_monitor.web import destinations as destination_forms  # noqa: PLC0415

        async with httpx.AsyncClient(timeout=settings.request_timeout_s) as http:
            destination_forms.check(args.kind, config, http)
    except validation.InvalidInputError as exc:
        print(exc.message, file=sys.stderr)
        return 2

    async with open_repo(settings) as repo:
        destination_id = await repo.destinations.add(
            kind=args.kind,
            name=args.name.strip() or args.kind,
            config=config,
            notify_status=args.status,
        )
    print(f"Added {args.kind} destination (id {destination_id}).")
    print("Route a search to it with: marktplaats-monitor watch <url> --to " + str(destination_id))
    return 0


async def _cmd_destinations(settings: Settings) -> int:
    async with open_repo(settings) as repo:
        destinations = await repo.destinations.all()
    if not destinations:
        print("No destinations yet.")
        return 0
    for destination in destinations:
        state = "active" if destination.active else "disabled"
        print(f"{destination.id}: {destination.name} ({destination.kind}, {state})")
    return 0


async def _cmd_pair_telegram(settings: Settings, args: argparse.Namespace) -> int:
    from marktplaats_monitor.botctl.telegram_bot import create_pairing  # noqa: PLC0415

    async with open_repo(settings) as repo:
        if await managed.telegram_token(settings, repo) is None:
            print(
                "Add your bot's token first: in the dashboard, Alerts, Add a place, Telegram "
                "(or set MARKTPLAATS_MONITOR_TELEGRAM_BOT_TOKEN). Talk to @BotFather on "
                "Telegram to "
                "create a bot and get one.",
                file=sys.stderr,
            )
            return 2
        _, code = await create_pairing(repo, args.name)

    username = args.bot_username.lstrip("@")
    bot = username or "<your bot's username>"
    print("For alerts in a private chat with your bot, open this link in Telegram:\n")
    print(f"  https://t.me/{bot}?start={code}\n")
    print("For a group, open this one instead and pick the group:\n")
    print(f"  https://t.me/{bot}?startgroup={code}\n")
    print("For a topic in a group, or a channel, add the bot there and send this in it:\n")
    print(f"  /start@{username} {code}\n" if username else f"  /start {code}\n")
    if not username:
        print("Pass --bot-username to have the links filled in for you.\n")
    print("The app must be running for this to work. It expires in 30 minutes.")
    return 0
