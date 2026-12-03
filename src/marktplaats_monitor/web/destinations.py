"""Turning the "where do alerts go" answers into a destination's stored config.

Each kind asks for what a person actually has in hand (a Discord webhook link, an ntfy
topic, an Apprise address or an e-mail address with an app password) and builds the
stored config from it. Every config is then handed to the real sender's constructor, the
one place that knows what a sender needs, so a bad address is refused here rather than
switched off in the background later.

The dashboard and the command line (`marktplaats-monitor destination`) both use these, so
the two never disagree about what works. Messages come in the reader's language; the
command line reads them in English.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Mapping
from typing import Any, Final
from urllib.parse import quote

import httpx

from marktplaats_monitor.deliver import SenderConfigError, build_sender
from marktplaats_monitor.deliver.ratelimit import RateLimits
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.validation import InvalidInputError

# Long enough for "Familiegroep, racefietsen", short enough for a card's title line.
MAX_NAME: Final = 80
_MAX_PORT: Final = 65535

_DISCORD_WEBHOOK = re.compile(
    r"^(?:https?://)?(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/(\d+)/([\w-]+)",
    re.IGNORECASE,
)
_DISCORD_CHANNEL = re.compile(r"discord(?:app)?\.com/channels/", re.IGNORECASE)
_NTFY_TOPIC = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_EMAIL = re.compile(r"^[^@\s]+@([^@\s]+\.[^@\s]+)$")
_MAIL_SERVER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")

# E-mail providers people pick from, as the domain Apprise knows their mail server by.
# "custom" is any other server, described by its address, port and kind of encryption.
EMAIL_PROVIDERS: Final = {
    "gmail": "gmail.com",
    "outlook": "outlook.com",
    "yahoo": "yahoo.com",
    "icloud": "icloud.com",
    "custom": "",
}

# How a custom mail server is reached: Apprise's mode and the usual port.
EMAIL_SECURITY: Final = {
    "starttls": ("starttls", 587),
    "ssl": ("ssl", 465),
    "none": ("insecure", 25),
}


def new_ntfy_topic() -> str:
    """A topic name nobody will guess: ntfy topics are public to anyone who knows them."""
    return f"mm-{secrets.token_hex(3)}-{secrets.token_hex(2)}"


def _field(form: Mapping[str, Any], key: str) -> str:
    value = form.get(key)
    return value.strip() if isinstance(value, str) else ""


def _refuse(field: str, key: str, language: Language) -> InvalidInputError:
    return InvalidInputError(field, t(f"web.dest.{key}", language))


def discord_url(raw: str, language: Language = "en") -> str:
    """A Discord webhook link, with or without https://, or a sentence saying what is wrong."""
    text = raw.strip()
    if not text:
        raise _refuse("discord_url", "discord_empty", language)
    if _DISCORD_CHANNEL.search(text):
        raise _refuse("discord_url", "discord_channel", language)
    match = _DISCORD_WEBHOOK.match(text)
    if match is None:
        raise _refuse("discord_url", "discord_not_webhook", language)
    return f"https://discord.com/api/webhooks/{match.group(1)}/{match.group(2)}"


def ntfy_config(raw: str, language: Language = "en") -> dict[str, Any]:
    """A topic name, or a full topic address on another server."""
    text = raw.strip().rstrip("/")
    if text.startswith(("https://", "http://")):
        return {"url": text}
    if not _NTFY_TOPIC.match(text):
        raise _refuse("ntfy_topic", "ntfy_topic", language)
    return {"topic": text}


def apprise_urls(raw: str, language: Language = "en") -> list[str]:
    """One Apprise address (mailtos://, tgram://, ...). Apprise itself says if it knows it."""
    text = raw.strip()
    if not text:
        raise _refuse("apprise_url", "apprise_empty", language)
    if "://" not in text:
        raise _refuse("apprise_url", "apprise_shape", language)
    return [text]


def email_url(form: Mapping[str, Any], language: Language = "en") -> str:
    """The Apprise mailto link for an e-mail address, its provider and an app password."""
    address = _field(form, "email_address")
    if _EMAIL.match(address) is None:
        raise _refuse("email_address", "email_address", language)
    provider = _field(form, "email_provider") or "gmail"
    if provider == "custom":
        return _custom_server_url(form, address, language)
    if provider not in EMAIL_PROVIDERS:
        raise _refuse("email_provider", "email_provider", language)
    password = _field(form, "email_password")
    if not password:
        raise _refuse("email_password", "email_password", language)
    user = address.split("@", 1)[0]
    host = EMAIL_PROVIDERS[provider]
    return f"mailtos://{quote(user, safe='')}:{quote(password, safe='')}@{host}?to={quote(address)}"


def _custom_server_url(form: Mapping[str, Any], address: str, language: Language) -> str:
    """A mail server given by hand: its name, port, encryption and an optional sign-in.

    The sign-in is optional because a relay on your own network often has none. Without
    a user name it signs in as the address itself, which is what most providers expect.
    """
    server = _field(form, "email_smtp").lower()
    if not server:
        raise _refuse("email_smtp", "email_smtp", language)
    if _MAIL_SERVER.match(server) is None:
        raise _refuse("email_smtp", "email_smtp_shape", language)
    security = _field(form, "email_security") or "starttls"
    if security not in EMAIL_SECURITY:
        raise _refuse("email_security", "email_security", language)
    mode, port = EMAIL_SECURITY[security]
    if raw_port := _field(form, "email_port"):
        if not raw_port.isdigit() or not 1 <= int(raw_port) <= _MAX_PORT:
            raise _refuse("email_port", "email_port", language)
        port = int(raw_port)
    user = _field(form, "email_user")
    password = _field(form, "email_password")
    if user and not password:
        raise _refuse("email_password", "email_user_password", language)
    login = f"{quote(user or address, safe='')}:{quote(password, safe='')}@" if password else ""
    scheme = "mailto" if security == "none" else "mailtos"
    sender = quote(address)
    return f"{scheme}://{login}{server}:{port}?smtp={server}&mode={mode}&from={sender}&to={sender}"


def build(
    kind: str, form: Mapping[str, Any], language: Language = "en"
) -> tuple[str, dict[str, Any]]:
    """The name and config a form describes. Raises InvalidInputError naming the field.

    Telegram is not built here: its config comes from pairing a chat.
    """
    name = _field(form, "name")[:MAX_NAME]
    match kind:
        case "discord":
            return name or "Discord", {"url": discord_url(_field(form, "discord_url"), language)}
        case "ntfy":
            topic = ntfy_config(_field(form, "ntfy_topic"), language)
            return name or t("web.dest.ntfy_name", language), topic
        case "apprise":
            if _field(form, "email_address"):
                urls = [email_url(form, language)]
            else:
                urls = apprise_urls(_field(form, "apprise_url"), language)
            return name or t("web.dest.apprise_name", language), {"urls": urls}
        case _:
            raise _refuse("kind", "kind", language)


def check(
    kind: str, config: dict[str, Any], http: httpx.AsyncClient, language: Language = "en"
) -> None:
    """Ask the real sender whether it can work with this config. Raises InvalidInputError."""
    if kind == "telegram":
        return
    try:
        build_sender(kind, config, client=http, limits=RateLimits(), telegram_token=None)
    except SenderConfigError as exc:
        raise InvalidInputError(
            "config", t("web.dest.wont_work", language, reason=str(exc))
        ) from exc
