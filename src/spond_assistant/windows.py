"""Local calendar arithmetic, UTC comparisons and bounded SDK queries."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .errors import IncompleteResultsError, NotFoundError

OSLO = ZoneInfo("Europe/Oslo")
PAGE_SIZE = 100
MAX_QUERIES = 64


@dataclass(frozen=True)
class Window:
    start: datetime
    stop: datetime

    @classmethod
    def upcoming(cls, now: datetime, days: int, offset: int = 0) -> Window:
        if not 1 <= days <= 365 or not 0 <= offset <= 365:
            raise NotFoundError("Days must be 1-365 and from-days must be 0-365.")
        local = now.astimezone(OSLO)
        start = local + timedelta(days=offset) if offset else local
        return cls(start.astimezone(UTC), (local + timedelta(days=offset + days)).astimezone(UTC))

    def covering_days(self) -> Window:
        # Include complete UTC days in the shared cache. Apply precise bounds on
        # each read, even on a cache hit, so an event can age out naturally.
        start = self.start.replace(hour=0, minute=0, second=0, microsecond=0)
        stop = self.stop.replace(hour=0, minute=0, second=0, microsecond=0)
        return Window(start, stop if stop == self.stop else stop + timedelta(days=1))


async def fetch_pages(
    window: Window,
    fetch: Callable[[Window], Awaitable[list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    """Bisect full pages by start time. Adjacent inclusive queries can overlap."""
    pending = [window]
    rows: list[dict[str, Any]] = []
    for _ in range(MAX_QUERIES):
        current = pending.pop()
        batch = await fetch(current)
        if len(batch) < PAGE_SIZE:
            rows.extend(batch)
            if not pending:
                return rows
            continue
        middle = (current.start + (current.stop - current.start) / 2).replace(microsecond=0)
        if middle <= current.start or middle >= current.stop:
            break
        pending.extend([Window(middle, current.stop), Window(current.start, middle)])
    raise IncompleteResultsError(
        "Spond event limit reached. Results may be incomplete. Narrow the window or group."
    )


def parse_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None
