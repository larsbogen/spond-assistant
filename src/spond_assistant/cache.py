"""Async TTL cache with copy isolation and concurrent-load de-duplication."""

from __future__ import annotations

import asyncio
import copy
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TypeVar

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


class TTLCache:
    def __init__(self) -> None:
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

    def set(self, key: str, value: object, ttl: float) -> None:
        self._entries[key] = _Entry(copy.deepcopy(value), time.monotonic() + ttl)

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
            value = await loader()
            self.set(key, value, ttl)
            return copy.deepcopy(value)

    def invalidate(self, *prefixes: str) -> None:
        for key in list(self._entries):
            if any(key.startswith(prefix) for prefix in prefixes):
                self._entries.pop(key, None)

    def clear(self) -> None:
        self._entries.clear()
