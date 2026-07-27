"""Async TTL cache with copy isolation and concurrent-load de-duplication."""

from __future__ import annotations

import asyncio
import copy
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar, cast

T = TypeVar("T")


@dataclass
class _Entry:
    value: object
    expires_at: float


class TTLCache:
    def __init__(self) -> None:
        self._entries: dict[str, _Entry] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def get(self, key: str, expected: type[T]) -> T | None:
        entry = self._entries.get(key)
        if entry is None or entry.expires_at <= time.monotonic():
            self._entries.pop(key, None)
            return None
        value = copy.deepcopy(entry.value)
        if not isinstance(value, expected):
            self._entries.pop(key, None)
            return None
        return cast(T, value)

    def set(self, key: str, value: object, ttl: float) -> None:
        self._entries[key] = _Entry(copy.deepcopy(value), time.monotonic() + ttl)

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
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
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
