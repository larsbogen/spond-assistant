"""Async TTL cache with copy isolation and concurrent-load de-duplication."""

from __future__ import annotations

import asyncio
import copy
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TypeVar, cast

T = TypeVar("T")


@dataclass
class _Entry:
    value: object
    expires_at: float


@dataclass
class _Guard:
    """A per-key load lock, kept only while at least one caller needs it."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    waiters: int = 0
    invalidated: bool = False


class TTLCache:
    def __init__(self, capacity: int = 512) -> None:
        if capacity < 1:
            raise ValueError("Cache capacity must be positive.")
        self.capacity = capacity
        self._entries: dict[str, _Entry] = {}
        self._guards: dict[str, _Guard] = {}

    def get(self, key: str, expected: type[T]) -> T | None:
        entry = self._entries.get(key)
        if entry is None or entry.expires_at <= time.monotonic():
            self._entries.pop(key, None)
            return None
        value = copy.deepcopy(entry.value)
        if not isinstance(value, expected):
            self._entries.pop(key, None)
            return None
        return value

    def find_in_maps(self, prefix: str, item_key: str) -> object | None:
        """Read the newest matching row without extending its source page's lifetime."""
        now = time.monotonic()
        for key, entry in reversed(self._entries.items()):
            if not key.startswith(prefix) or entry.expires_at <= now:
                continue
            value = entry.value
            if isinstance(value, dict):
                rows = cast(dict[str, object], value)
                if item_key in rows:
                    return copy.deepcopy(rows[item_key])
        return None

    def set(self, key: str, value: object, ttl: float) -> None:
        now = time.monotonic()
        self._entries.pop(key, None)
        if len(self._entries) >= self.capacity:
            expired = [k for k, v in self._entries.items() if v.expires_at <= now]
            for expired_key in expired:
                del self._entries[expired_key]
            if len(self._entries) >= self.capacity:
                self._entries.pop(next(iter(self._entries)))
        self._entries[key] = _Entry(copy.deepcopy(value), now + ttl)

    @asynccontextmanager
    async def _guarded(self, key: str) -> AsyncGenerator[None, None]:
        """Serialize loads for one key without retaining a lock per key seen.

        Registering and releasing a waiter never awaits, so on the single event
        loop no caller can observe a guard between its last release and its
        removal. Concurrent callers therefore still share one lock.
        """
        guard = self._guards.get(key)
        if guard is None:
            guard = _Guard()
            self._guards[key] = guard
        guard.waiters += 1
        try:
            async with guard.lock:
                yield
        finally:
            guard.waiters -= 1
            if guard.waiters <= 0 and self._guards.get(key) is guard:
                del self._guards[key]

    async def get_or_load(
        self,
        key: str,
        ttl: float,
        loader: Callable[[], Awaitable[T]],
        expected: type[T],
    ) -> T:
        cached = self.get(key, expected)
        if cached is not None:
            return cached
        async with self._guarded(key):
            cached = self.get(key, expected)
            if cached is not None:
                return cached
            guard = self._guards[key]
            guard.invalidated = False
            value = await loader()
            if not guard.invalidated:
                self.set(key, value, ttl)
            return copy.deepcopy(value)

    def invalidate(self, *prefixes: str) -> None:
        for key, guard in self._guards.items():
            if key.startswith(prefixes):
                guard.invalidated = True
        for key in list(self._entries):
            if any(key.startswith(prefix) for prefix in prefixes):
                self._entries.pop(key, None)

    def clear(self) -> None:
        self.invalidate("")
