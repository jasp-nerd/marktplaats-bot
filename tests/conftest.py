from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from aiogram.types import Chat, ForumTopicCreated, Message, MessageEntity, User

from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Database, Repo, apply_pending
from marktplaats_monitor.marktplaats.models import Listing
from marktplaats_monitor.marktplaats.transport import Method, Params, Response
from marktplaats_monitor.telemetry import recorder
from tests.fakes import listing

# What uvicorn reports for a browser on this computer. Starlette's test client says
# "testclient", which is no address at all, and a dashboard listening beyond loopback
# refuses any visitor it cannot place on a private network.
LOCAL_CLIENT = ("127.0.0.1", 50000)


class ScriptedTransport:
    """Answers with whatever the test lined up, and records every request it was sent."""

    def __init__(self, *responses: Response | Exception) -> None:
        self.responses: list[Response | Exception] = list(responses)
        self.requests: list[dict[str, Any]] = []

    def queue(self, *responses: Response | Exception) -> None:
        self.responses.extend(responses)

    async def request(
        self,
        method: Method,
        url: str,
        *,
        headers: dict[str, str],
        params: Params | None = None,
        follow_redirects: bool = False,
    ) -> Response:
        self.requests.append(
            {
                "method": method,
                "url": url,
                "headers": headers,
                "params": params or [],
                "follow": follow_redirects,
            }
        )
        if not self.responses:
            raise AssertionError(f"unexpected request to {url}")
        answer = self.responses.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def aclose(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _no_usage_statistics_left_over() -> Iterator[None]:
    """A test that switches recording on must not leave it on for the next one."""
    yield
    recorder.deactivate()


@pytest.fixture
def transport() -> ScriptedTransport:
    return ScriptedTransport()


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = Database(tmp_path / "test.db")
    await database.connect()
    await apply_pending(database)
    yield database
    await database.close()


@pytest.fixture
def repo(db: Database) -> Repo:
    return Repo(db)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        db_path=tmp_path / "test.db",
        poll_default_interval_s=60,
        first_run_mode="silent",
        # Pinned: the default is now this computer's own zone, and quiet-hours tests
        # build their windows in UTC.
        timezone="UTC",
    )


@pytest.fixture
def make_listing() -> Callable[..., Listing]:
    """Builds listings as a search row gives them (see tests/fakes.py)."""
    return listing


def telegram_message(
    chat_id: int,
    text: str,
    *,
    chat_type: str = "private",
    title: str | None = None,
    first_name: str | None = "me",
    thread_id: int | None = None,
    topic: str | None = None,
) -> Message:
    """A message as Telegram delivers it to the bot, command entity included.

    `topic` makes it a message in a forum topic of that name, which Telegram sends as a
    reply to the topic's opening service message.
    """
    command_length = len(text.split(maxsplit=1)[0]) if text.startswith("/") else 0
    private = chat_type == "private"
    chat = Chat(id=chat_id, type=chat_type, title=None if private else title, first_name=first_name)
    opening = None
    if topic is not None:
        opening = Message(
            message_id=thread_id or 1,
            date=datetime.now(tz=UTC),
            chat=chat,
            forum_topic_created=ForumTopicCreated(name=topic, icon_color=0x6FB9F0),
        )
    return Message(
        message_id=100,
        date=datetime.now(tz=UTC),
        chat=chat,
        from_user=User(id=abs(chat_id), is_bot=False, first_name=first_name or "someone"),
        text=text,
        message_thread_id=thread_id,
        is_topic_message=True if thread_id is not None else None,
        reply_to_message=opening,
        entities=(
            [MessageEntity(type="bot_command", offset=0, length=command_length)]
            if command_length
            else None
        ),
    )
