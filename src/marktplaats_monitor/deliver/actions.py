"""What the buttons under a Telegram alert carry, and how the bot reads them back.

Telegram hands a pressed button's `callback_data` (at most 64 bytes) back to the bot. A
custom Telegram client can send any data it likes for any message the bot wrote, so in a
shared group anyone could forge "block seller 123". Every button is therefore signed with
a key derived from the bot token: eight characters of HMAC, which fits the limit with room
to spare and needs no table of issued buttons. A new token makes old buttons say they are
outdated, which is the honest answer anyway.

Format: `<verb>:<field>:...:<signature>`. Verbs:

    h:<market>:<item id>              hide the listing
    b:<market>:<seller id>            block the seller in every search
    w:<site>:<item id>                watch the listing's price
    a:<market>:<item id>:<search id>  ask the AI about it ("-" without a search)
    m:<search id>                     mute the search for an hour
    s:<proposal>:<choice>             a choice in the bot's own "add this search?" message
    x                                 a button already pressed: does nothing
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from dataclasses import dataclass
from typing import Final

MAX_CALLBACK_BYTES: Final = 64
SIGNATURE_CHARS: Final = 8
DONE: Final = "x"

HIDE, BLOCK, WATCH, AI, MUTE, PROPOSAL = "h", "b", "w", "a", "m", "s"
VERBS: Final = frozenset({HIDE, BLOCK, WATCH, AI, MUTE, PROPOSAL})


@dataclass(frozen=True, slots=True)
class Action:
    verb: str
    fields: tuple[str, ...]


def callback_key(bot_token: str) -> bytes:
    """The signing key for one bot. Derived, so nothing new has to be stored."""
    return hashlib.sha256(b"marktplaats-monitor callback:" + bot_token.encode()).digest()


def _signature(key: bytes, payload: str) -> str:
    digest = hmac.new(key, payload.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode()[:SIGNATURE_CHARS]


def encode(key: bytes, verb: str, *fields: str | int) -> str:
    """Signed callback data. Raises ValueError if it would not fit Telegram's 64 bytes."""
    parts = [verb, *(str(field) for field in fields)]
    if verb not in VERBS or any(":" in part or not part for part in parts):
        raise ValueError(f"cannot encode {parts!r}")
    payload = ":".join(parts)
    data = f"{payload}:{_signature(key, payload)}"
    if len(data.encode()) > MAX_CALLBACK_BYTES:
        raise ValueError(f"callback data over {MAX_CALLBACK_BYTES} bytes: {payload!r}")
    return data


def decode(key: bytes, data: str) -> Action | None:
    """The action a button carries, or None when it is unsigned, forged or outdated."""
    payload, _, signature = data.rpartition(":")
    if not payload or not hmac.compare_digest(signature, _signature(key, payload)):
        return None
    verb, *fields = payload.split(":")
    if verb not in VERBS:
        return None
    return Action(verb, tuple(fields))
