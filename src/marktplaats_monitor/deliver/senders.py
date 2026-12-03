"""The sender for a destination, from its kind and its settings."""

from __future__ import annotations

from typing import Any

import httpx

from marktplaats_monitor.deliver import actions
from marktplaats_monitor.deliver.apprise import AppriseSender
from marktplaats_monitor.deliver.base import Sender, SenderConfigError
from marktplaats_monitor.deliver.discord import DiscordSender
from marktplaats_monitor.deliver.ntfy import NtfySender
from marktplaats_monitor.deliver.ratelimit import RateLimits
from marktplaats_monitor.deliver.telegram import ChatMoved, TelegramApi, TelegramSender
from marktplaats_monitor.deliver.webhook import WebhookSender


def build_sender(
    kind: str,
    config: dict[str, Any],
    *,
    client: httpx.AsyncClient,
    limits: RateLimits,
    telegram_token: str | None,
    on_chat_moved: ChatMoved | None = None,
) -> Sender:
    """The sender for a destination, or `SenderConfigError` saying what is missing.

    `telegram_token` is the bot's token as it is now: it can be set or changed from the
    dashboard while the app runs, so it is passed in rather than read from settings.
    `limits` is shared by every sender, so platform limits hold across destinations.
    """
    match kind:
        case "telegram":
            if not telegram_token:
                raise SenderConfigError(
                    "a Telegram destination exists but no bot token is set; add it on the "
                    "Alerts page"
                )
            return TelegramSender(
                config,
                api=TelegramApi(telegram_token, client),
                callback_key=actions.callback_key(telegram_token),
                limits=limits,
                on_chat_moved=on_chat_moved,
            )
        case "discord":
            return DiscordSender(config, client=client, limits=limits)
        case "ntfy":
            return NtfySender(config, client=client, limits=limits)
        case "webhook":
            return WebhookSender(config, client=client, limits=limits)
        case "apprise":
            return AppriseSender(config)
        case unknown:
            raise SenderConfigError(f"unknown destination type {unknown!r}")
