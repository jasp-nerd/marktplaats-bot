"""A daily ceiling on what the AI may spend.

Alerts never wait on this: once today's spend reaches the budget the service simply stops
asking, and alerts go out without an AI line until the day turns over.

Only costs the provider reports count (OpenRouter and the `claude -p` command report them;
OpenAI, Gemini and Groq do not, and local models are free), booked per answer as it
arrives, so a reply that ends in an error counts too; a call cut off by the timeout does
not, because its cost never arrives. Up to the service's four
concurrent calls can be in flight when the ceiling is reached, so a day can end a few
tenths of a cent over: checking before each call cannot know the cost of calls not yet
answered.

The day is the computer's local day. `MemorySpendStore` forgets on restart; the database
implements `SpendStore` to remember.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import Protocol

from marktplaats_monitor.ai.providers import AiError


class BudgetExceededError(AiError):
    """Today's AI budget is used up."""

    def __init__(self, spent_usd: float, limit_usd: float) -> None:
        super().__init__("budget", f"spent ${spent_usd:.4f} of ${limit_usd:.2f} today")
        self.spent_usd = spent_usd
        self.limit_usd = limit_usd


class SpendStore(Protocol):
    async def spent_on(self, day: date) -> float: ...

    async def add(self, day: date, usd: float) -> None: ...


class MemorySpendStore:
    """Spend per day in memory, today only."""

    def __init__(self) -> None:
        self._day: date | None = None
        self._spent = 0.0

    async def spent_on(self, day: date) -> float:
        return self._spent if day == self._day else 0.0

    async def add(self, day: date, usd: float) -> None:
        if day != self._day:
            self._day, self._spent = day, 0.0
        self._spent += usd


def local_today() -> date:
    return datetime.now().astimezone().date()


class Budget:
    """Today's spend against a limit. A limit of None means no limit."""

    def __init__(
        self,
        limit_usd: float | None,
        store: SpendStore | None = None,
        *,
        today: Callable[[], date] = local_today,
    ) -> None:
        self.limit_usd = limit_usd
        self._store = store or MemorySpendStore()
        self._today = today

    async def check(self) -> None:
        """Raise BudgetExceededError when today's spend has reached the limit."""
        if self.limit_usd is None:
            return
        spent = await self._store.spent_on(self._today())
        if spent >= self.limit_usd:
            raise BudgetExceededError(spent, self.limit_usd)

    async def record(self, cost_usd: float | None) -> None:
        if cost_usd:
            await self._store.add(self._today(), cost_usd)

    async def spent_today(self) -> float:
        return await self._store.spent_on(self._today())
