"""Storage: the connection, migrations, and every SQL statement in the app.

`Repo` gathers one small repository per domain, so callers hold one object and read as
`repo.searches.add(...)`, `repo.outbox.claim(...)`; each domain's SQL lives in its own
module next to this one.
"""

from __future__ import annotations

from marktplaats_bot.db.ai import AiVerdicts
from marktplaats_bot.db.connection import Database
from marktplaats_bot.db.destinations import Destinations
from marktplaats_bot.db.feed import Feed
from marktplaats_bot.db.housekeeping import Housekeeping
from marktplaats_bot.db.listings import Listings
from marktplaats_bot.db.migrations import apply_pending, current_version
from marktplaats_bot.db.outbox import Outbox
from marktplaats_bot.db.searches import Searches
from marktplaats_bot.db.sellers import Sellers
from marktplaats_bot.db.settings import Settings, State, WebSessions
from marktplaats_bot.db.stats import Stats
from marktplaats_bot.db.watches import Watches


class Repo:
    """Every repository over one database."""

    def __init__(self, db: Database, *, keep_raw: bool = False) -> None:
        self.db = db
        self.searches = Searches(db)
        self.listings = Listings(db, keep_raw=keep_raw)
        self.outbox = Outbox(db)
        self.destinations = Destinations(db)
        self.watches = Watches(db)
        self.sellers = Sellers(db)
        self.feed = Feed(db)
        self.stats = Stats(db)
        self.settings = Settings(db)
        self.state = State(db)
        self.sessions = WebSessions(db)
        self.ai = AiVerdicts(db)
        self.housekeeping = Housekeeping(db)


__all__ = ["Database", "Repo", "apply_pending", "current_version"]
