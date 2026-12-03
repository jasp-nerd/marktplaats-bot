"""The Alerts page's "what it looks like": a sample alert drawn from what would be sent.

`deliver.preview_payload` returns the exact message a Discord or Telegram place would
receive for an invented listing, with that place's own options. This turns that message
into something a browser can show (partials/sample_alert.html): the text with its bold
and small lines, the photos and the buttons. Nothing here decides what an alert says; a
change to the senders shows up here without a change to this file.

Everything is escaped first and only a short list of tags is let back in, since a
Telegram caption is HTML and a listing's title is whatever the seller typed.
"""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Any, Final

from marktplaats_monitor.deliver import preview_payload
from marktplaats_monitor.i18n import Language, t

# Discord component types (Components V2): container, text, thumbnail, gallery, button.
_CONTAINER, _TEXT, _THUMBNAIL, _GALLERY, _BUTTON = 17, 10, 11, 12, 2

_BOLD = re.compile(r"\*\*(.+?)\*\*")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MENTION = re.compile(r"&lt;@(&amp;)?!?(\d+)&gt;")
_TIMESTAMP = re.compile(r"&lt;t:\d+:R&gt;")
_ESCAPED = re.compile(r"\\([\\*_~|`>#\-\[\]()<:])")

# The tags a Telegram message may keep.
_KEEP: Final = {"b", "strong", "i", "em", "u", "blockquote"}
# Photos the page may show: its own sample photo, or one on the web.
_PHOTO_PREFIXES: Final = ("https://", "/static/")
_MAX_PHOTOS: Final = 4


def look(
    destination_kind: str, config: dict[str, Any], language: Language
) -> dict[str, Any] | None:
    """A sample alert for the page, or None for kinds that have no picture worth drawing."""
    match destination_kind:
        case "discord":
            return _discord(preview_payload("discord", config=config, language=language)[0])
        case "telegram":
            payload = preview_payload("telegram", config=config, language=language)[0]
            return _telegram(payload, language)
        case _:
            return None


def _photos(found: list[str]) -> list[str]:
    return [p for p in found if p.startswith(_PHOTO_PREFIXES)][:_MAX_PHOTOS]


def _discord(payload: dict[str, Any]) -> dict[str, Any]:
    lines: list[dict[str, Any]] = []
    photos: list[str] = []
    buttons: list[str] = []
    for block in payload.get("components") or []:
        for part in _flatten(block):
            kind = part.get("type")
            if kind == _TEXT:
                lines.extend(_discord_text(str(part.get("content") or "")))
            elif kind in {_GALLERY, _THUMBNAIL}:
                media = part.get("items") or [part]
                photos.extend(str((m.get("media") or {}).get("url") or "") for m in media)
            elif kind == _BUTTON and part.get("label"):
                buttons.append(str(part["label"]))
    return {
        "kind": "discord",
        "name": payload.get("username") or "marktplaats-monitor",
        "lines": lines,
        "photos": _photos(photos),
        "html": "",
        "buttons": [buttons],
    }


def _flatten(block: dict[str, Any]) -> list[dict[str, Any]]:
    """Every component inside a block, the block itself first, in reading order."""
    found = [block]
    for child in block.get("components") or []:
        found.extend(_flatten(child))
    if accessory := block.get("accessory"):
        found.append(accessory)
    return found


def _discord_text(content: str) -> list[dict[str, Any]]:
    lines = []
    for raw in content.splitlines():
        small = raw.startswith("-# ")
        heading = raw.startswith("### ")
        plain = _LINK.sub(r"\1", raw.removeprefix("-# ").removeprefix("### "))
        text = html.escape(_ESCAPED.sub(r"\1", plain), quote=False)
        text = _BOLD.sub(r"<b>\1</b>", text)
        text = _MENTION.sub("@…", text)
        text = _TIMESTAMP.sub("", text)
        lines.append({"html": f"<b>{text}</b>" if heading else text, "small": small})
    return lines


def _telegram(payload: dict[str, Any], language: Language) -> dict[str, Any]:
    params = payload.get("params") or {}
    body = str(params.get("caption") or params.get("text") or "")
    photos = [str(params["photo"])] if params.get("photo") else []
    clean = _Sanitiser()
    clean.feed(body)
    keyboard = (params.get("reply_markup") or {}).get("inline_keyboard") or []
    return {
        "kind": "telegram",
        "name": t("web.alerts.sample_bot", language),
        "lines": [],
        "html": clean.text().replace("\n", "<br>"),
        "photos": _photos(photos),
        "buttons": [[str(b.get("text") or "") for b in row] for row in keyboard],
    }


class _Sanitiser(HTMLParser):
    """Telegram's HTML with only plain formatting kept; links become plain text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._out: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if tag == "br":
            self._out.append("\n")
        elif tag in _KEEP:
            self._out.append(f"<{tag}>")

    def handle_endtag(self, tag: str) -> None:
        if tag in _KEEP:
            self._out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        self._out.append(html.escape(data, quote=False))

    def text(self) -> str:
        return "".join(self._out).strip()
