"""Live check of the alert senders against real Telegram and Discord. Not part of CI.

Sends, per platform: the sample racefiets alert with "AI verdict on its way", then edits
the AI verdict into that same message, then a price-drop alert, then marks that one
reserved by editing it. Seven or eight messages in all. Discord messages are read back
through the webhook's message API, so the script shows what Discord actually stored.

    uv run python scripts/live_alerts.py --env-file path/to/secrets.env
    uv run python scripts/live_alerts.py --only telegram

Reads TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID and DISCORD_WEBHOOK_URL from the environment or
the env file and never prints them. The photo is a real Marktplaats image from a recorded
fixture; the listing around it is the invented sample.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx

from marktplaats_monitor.deliver import actions
from marktplaats_monitor.deliver.base import SendResult
from marktplaats_monitor.deliver.discord import DiscordSender
from marktplaats_monitor.deliver.discord import parse_ref as discord_ref
from marktplaats_monitor.deliver.preview import sample_alert
from marktplaats_monitor.deliver.render import Alert
from marktplaats_monitor.deliver.telegram import TelegramApi, TelegramSender
from marktplaats_monitor.marktplaats.parse import parse_listing

FIXTURE = Path(__file__).parent.parent / "tests" / "fixtures" / "marktplaats" / "search_nl.json"


def load_env(path: Path | None) -> dict[str, str]:
    values = dict(os.environ)
    if path is not None:
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and not line.lstrip().startswith("#"):
                values.setdefault(key.strip(), value.strip().strip("'\""))
    return values


def fixture_photo() -> str:
    rows = json.loads(FIXTURE.read_text(encoding="utf-8"))["body"]["listings"]
    return next(p for row in rows for p in parse_listing(row, "nl").photo_urls)


def alerts(photo: str) -> tuple[Alert, Alert]:
    """The first alert (verdict pending, AI offered) and a price drop, both invented."""
    first = sample_alert("nl", photo=photo)
    first = replace(first, ai_pending=True, search_id=1)
    drop = sample_alert("nl", kind="price_drop", index=1, photo=photo)
    return first, replace(drop, search_id=1)


def report(step: str, result: SendResult) -> None:
    state = "delivered" if result.delivered else f"FAILED: {result.failure} ({result.problem})"
    print(f"{step}: {state} refs={list(result.refs.values())}")


async def telegram(env: dict[str, str], photo: str, client: httpx.AsyncClient) -> None:
    token = env["TELEGRAM_BOT_TOKEN"]
    sender = TelegramSender(
        {"chat_id": env["TELEGRAM_CHAT_ID"]},
        api=TelegramApi(token, client),
        callback_key=actions.callback_key(token),
    )
    first, drop = alerts(photo)
    sent = await sender.send([first])
    report("telegram alert", sent)
    ref = sent.refs.get(first.outbox_id)
    if ref:
        edited = sample_alert("nl", kind="ai_update", photo=photo)
        report("telegram ai edit", await sender.send([replace(edited, edit_ref=ref, search_id=1)]))
    dropped = await sender.send([drop])
    report("telegram price drop", dropped)
    if drop_ref := dropped.refs.get(drop.outbox_id):
        reserved = replace(drop, kind="reserved", edit_ref=drop_ref)
        report("telegram reserved edit", await sender.send([reserved]))


async def discord(env: dict[str, str], photo: str, client: httpx.AsyncClient) -> None:
    url = env["DISCORD_WEBHOOK_URL"]
    sender = DiscordSender({"url": url}, client=client)
    first, drop = alerts(photo)
    sent = await sender.send([first])
    report("discord alert", sent)
    ref = sent.refs.get(first.outbox_id)
    if ref:
        edited = sample_alert("nl", kind="ai_update", photo=photo)
        report("discord ai edit", await sender.send([replace(edited, edit_ref=ref)]))
        await read_back(client, url, ref)
    dropped = await sender.send([drop])
    report("discord price drop", dropped)
    if drop_ref := dropped.refs.get(drop.outbox_id):
        report(
            "discord reserved edit",
            await sender.send([replace(drop, kind="reserved", edit_ref=drop_ref)]),
        )
        await read_back(client, url, drop_ref)


async def read_back(client: httpx.AsyncClient, url: str, ref: str) -> None:
    """What Discord stored for a message: its text displays, buttons and photos."""
    target = discord_ref(ref)
    if target is None:
        return
    # Discord's read side lags a moment behind an edit.
    await asyncio.sleep(2.0)
    response = await client.get(f"{url.rstrip('/')}/messages/{target[0]}", timeout=20.0)
    print(f"discord read back {response.status_code}")
    body: dict[str, Any] = response.json()

    def walk(component: dict[str, Any], depth: int = 0) -> None:
        kind = component.get("type")
        if kind == 10:  # noqa: PLR2004 - text display
            print(
                "  " * depth
                + "TEXT "
                + component["content"].replace("\n", "\n" + "  " * depth + "     ")
            )
        elif kind == 2:  # noqa: PLR2004 - button
            print("  " * depth + f"BUTTON {component.get('label')}")
        elif kind == 12:  # noqa: PLR2004 - gallery
            print("  " * depth + f"GALLERY {len(component.get('items', []))} photo(s)")
        for child in component.get("components", []):
            walk(child, depth + 1)

    for component in body.get("components", []):
        walk(component)


async def show_telegram_result(response: httpx.Response) -> None:
    """Print what Telegram stored for each message it accepted: caption and buttons."""
    if "api.telegram.org" not in str(response.request.url):
        return
    await response.aread()
    result = response.json().get("result")
    if isinstance(result, dict):
        text = result.get("caption") or result.get("text") or ""
        rows = (result.get("reply_markup") or {}).get("inline_keyboard", [])
        print("  stored:", text.replace("\n", " | "))
        print("  buttons:", [[button["text"] for button in row] for row in rows])


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--only", choices=("telegram", "discord"))
    args = parser.parse_args()
    env = load_env(args.env_file)
    photo = fixture_photo()
    async with httpx.AsyncClient(event_hooks={"response": [show_telegram_result]}) as client:
        if args.only in (None, "telegram"):
            await telegram(env, photo, client)
        if args.only in (None, "discord"):
            await discord(env, photo, client)


if __name__ == "__main__":
    asyncio.run(main())
