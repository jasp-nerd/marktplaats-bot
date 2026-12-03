"""Everything else, through Apprise.

Apprise speaks to over a hundred services, each configured by one URL: email (`mailtos://`),
Slack, Pushover, Gotify, Matrix, Signal, Home Assistant and so on. Building each of those
natively would be a lot of code for channels a few people use, and Apprise already knows how
each one wants its formatting: we hand it markdown plus the photo, and it converts per
service. Email is why it is a core dependency: it is the one channel everybody already has.

One destination may list several services. If some accept an alert and others refuse it,
the alert counts as delivered: retrying would send it again to the services that already
have it, and a duplicate in every working inbox is worse than a gap in the broken one. The
log says which failed. Only when every service refuses is the alert retried.
"""

from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import Iterator
from typing import Any, Final

import apprise

from marktplaats_monitor.deliver.base import SenderConfigError, SendResult
from marktplaats_monitor.deliver.render import (
    APP_NAME,
    Alert,
    Bundling,
    ListingView,
    bundle,
    parse_bundling,
    view,
)
from marktplaats_monitor.deliver.sendloop import Message, Outcome, send_all
from marktplaats_monitor.log import get_logger

log = get_logger(__name__)

# Apprise calls services one after another, so this caps each service, not the whole send.
TIMEOUT_S: Final = 20.0
MAX_BATCH: Final = 5
DIGEST_AFTER: Final = 2

# For quiet hours: the option that makes a service deliver without a sound, for the services
# that have one. Apprise reads these from each address rather than per message, so a silent
# alert goes out through a copy of the addresses with it added.
_QUIET_OPTION: Final = {
    "tgram": ("silent", "yes"),
    "pover": ("priority", "low"),
    "ntfy": ("priority", "low"),
    "ntfys": ("priority", "low"),
    "gotify": ("priority", "low"),
    "gotifys": ("priority", "low"),
}

# Email gets the links written out: Apprise makes an email's plain-text part from its HTML
# part, and that keeps a link's words but drops its address.
_EMAIL_SCHEMES: Final = frozenset({"mailto", "mailtos"})
_EMAIL, _OTHERS = "email", "others"

_MARKDOWN_SPECIAL = re.compile(r"([\\`*_\[\]()])")
# A zero-width space after @ keeps "@everyone" readable and unpingable, as in discord.py.
_NO_MENTION: Final = "@\u200b"
# Titles are shown as plain text by some services (an email's subject) and merged into the
# markdown or HTML body by others (Discord, Telegram, Slack), so they get look-alikes
# rather than backslashes: no link, no tag and no mention survives either way.
_TITLE_TEXT: Final = str.maketrans(
    {"[": "(", "]": ")", "<": "\u2039", ">": "\u203a", "@": _NO_MENTION}
)


def escape_markdown(text: str) -> str:
    """User text made inert for generic markdown: no links, emphasis, raw HTML, Slack's
    <!channel> or an @everyone ping."""
    escaped = _MARKDOWN_SPECIAL.sub(r"\\\1", text).replace("<", "&lt;")
    return escaped.replace("@", _NO_MENTION)


def plain_title(text: str) -> str:
    """User text made safe as a notification's title."""
    return text.translate(_TITLE_TEXT)


def _links(listing: ListingView) -> list[tuple[str, str]]:
    links = [
        (listing.text("alert.button.open"), listing.url),
        (listing.text("alert.button.app"), listing.app_url),
    ]
    if listing.search_link:
        links.append((listing.text("alert.button.search"), listing.search_link))
    return links


def listing_message(listing: ListingView, *, links_written_out: bool = False) -> tuple[str, str]:
    """A title and a markdown body for one alert."""
    ai = listing.ai
    ai_lines = []
    if ai is not None:
        first = f"**{ai.headline}**" + (f" {escape_markdown(ai.summary)}" if ai.summary else "")
        ai_lines = [first, *(escape_markdown(x) for x in (ai.price, *ai.red_flags, ai.ask) if x)]
    elif listing.ai_pending:
        ai_lines = [listing.ai_pending]
    price = f"**{escape_markdown(listing.price)}**" + (
        f" ~~{escape_markdown(listing.previous_price)}~~" if listing.previous_price else ""
    )
    lines = [
        f"**[{escape_markdown(listing.title)}]({listing.url})**",
        " · ".join(part for part in (price, listing.deal_badge, listing.bids) if part),
        *(escape_markdown(line) for line in listing.details),
        "\n".join(ai_lines),
        " · ".join(escape_markdown(p) for p in (listing.search_name, listing.speed) if p),
    ]
    if links_written_out:
        lines.extend(f"{label}: <{url}>" for label, url in _links(listing))
    else:
        lines.append(" · ".join(f"[{label}]({url})" for label, url in _links(listing)))
    title = listing.first_line
    if listing.kind == "ai_update":
        title = listing.text("alert.ai.follow_up", title=listing.title)
    return plain_title(title)[:250], "\n\n".join(line for line in lines if line)


def digest_message(listings: list[ListingView]) -> tuple[str, str]:
    first = listings[0]
    title = first.text("alert.digest.heading", n=len(listings))
    lines = [
        f"**{escape_markdown(listing.price)}** · [{escape_markdown(listing.title)}]({listing.url})"
        + (f" · {escape_markdown(listing.place)}" if listing.place else "")
        for listing in listings
    ]
    return title, "\n\n".join(lines)


@contextlib.contextmanager
def _apprise_silenced() -> Iterator[None]:
    """Apprise's own log off while addresses are added.

    Refusing an address, it logs it, and an address usually holds a password or token.
    Adding addresses is synchronous, so nothing else of Apprise's runs meanwhile.
    """
    logger = logging.getLogger("apprise")
    was_disabled = logger.disabled
    logger.disabled = True
    try:
        yield
    finally:
        logger.disabled = was_disabled


def quiet_url(url: str) -> str:
    """An Apprise address made to deliver without a sound, where its service can."""
    scheme = url.split("://", 1)[0].lower()
    if scheme not in _QUIET_OPTION:
        return url
    key, value = _QUIET_OPTION[scheme]
    url = re.sub(rf"([?&]){key}=[^&#]*&?", r"\1", url).rstrip("?&")
    return f"{url}{'&' if '?' in url else '?'}{key}={value}"


def _urls(config: dict[str, Any]) -> list[str]:
    raw = config.get("urls")
    if isinstance(raw, str):
        raw = [raw]
    found = [str(url).strip() for url in raw or [] if str(url).strip()]
    if not found:
        raise SenderConfigError("apprise destination needs 'urls': one or more Apprise URLs")
    return found


class AppriseSender:
    """Sends alerts to every Apprise URL configured."""

    kind = "apprise"

    def __init__(self, config: dict[str, Any]) -> None:
        self._loud = apprise.Apprise()
        self._quiet = apprise.Apprise()
        self._groups: set[str] = set()
        for position, url in enumerate(_urls(config), start=1):
            group = _EMAIL if url.split("://", 1)[0].lower() in _EMAIL_SCHEMES else _OTHERS
            self._groups.add(group)
            with _apprise_silenced():
                added = self._loud.add(url, tag=group) and self._quiet.add(
                    quiet_url(url), tag=group
                )
            if not added:
                raise SenderConfigError(f"Apprise does not recognise URL number {position}")
        self._bundling: Bundling = parse_bundling(config.get("bundle"))

    @property
    def max_batch(self) -> int:
        return MAX_BATCH

    async def send(self, alerts: list[Alert]) -> SendResult:
        groups = bundle(
            [view(alert) for alert in alerts], self._bundling, digest_after=DIGEST_AFTER
        )
        messages = [
            Message(
                {"group": group},
                tuple(listing.outbox_id for listing in group),
            )
            for group in groups
        ]
        return await send_all(messages, self._post)

    async def send_status(self, message_text: str) -> SendResult:
        outcome = await self._loud.async_notify(
            body=message_text,
            title=APP_NAME,
            notify_type=apprise.NotifyType.WARNING,
            timeout=TIMEOUT_S,
        )
        if outcome:
            return SendResult()
        return SendResult(
            error=f"Apprise could not deliver to {outcome.failed_count} service(s)",
            problem="alert.problem.apprise_failed",
        )

    async def aclose(self) -> None:
        """Nothing to close: Apprise opens and closes a connection per notification."""

    async def _post(self, request: Message) -> Outcome:
        group: list[ListingView] = request.payload["group"]
        services = self._quiet if all(listing.silent for listing in group) else self._loud
        delivered = failed = 0
        for tag in sorted(self._groups):
            if len(group) > 1:
                title, body = digest_message(group)
            else:
                title, body = listing_message(group[0], links_written_out=tag == _EMAIL)
            photo = group[0].photos[0] if len(group) == 1 and group[0].photos else None
            outcome = await services.async_notify(
                body=body,
                title=title,
                body_format=apprise.NotifyFormat.MARKDOWN,
                attach=photo,
                timeout=TIMEOUT_S,
                tag=tag,
            )
            delivered += outcome.success_count
            failed += outcome.failed_count
        if delivered:
            if failed:
                log.warning("apprise.partly_delivered", delivered=delivered, failed=failed)
            return Outcome.sent()
        return Outcome.transient(
            f"Apprise could not deliver to {failed} service(s)", "alert.problem.apprise_failed"
        )
