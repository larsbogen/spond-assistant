from __future__ import annotations

import asyncio

import pytest

from spond_assistant.cache import TTLCache


@pytest.mark.asyncio
async def test_distinct_keys_do_not_retain_locks() -> None:
    cache = TTLCache()

    async def load() -> list[str]:
        return ["value"]

    for index in range(50):
        await cache.get_or_load(f"event:{index}", 60.0, load, list)

    assert len(cache._entries) == 50
    assert cache._guards == {}


@pytest.mark.asyncio
async def test_concurrent_loads_share_one_lock_and_release_it() -> None:
    cache = TTLCache()
    calls = 0
    started = asyncio.Event()
    release = asyncio.Event()

    async def load() -> list[str]:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return ["value"]

    waiters = [
        asyncio.create_task(cache.get_or_load("events:all", 60.0, load, list)) for _ in range(5)
    ]
    await started.wait()
    await asyncio.sleep(0)
    assert cache._guards["events:all"].waiters == 5

    release.set()
    results = await asyncio.gather(*waiters)

    assert calls == 1
    assert all(result == ["value"] for result in results)
    assert cache._guards == {}


@pytest.mark.asyncio
async def test_failed_load_releases_the_lock() -> None:
    cache = TTLCache()

    async def failing() -> list[str]:
        raise RuntimeError("upstream failed")

    with pytest.raises(RuntimeError):
        await cache.get_or_load("events:all", 60.0, failing, list)

    assert cache._guards == {}

    async def load() -> list[str]:
        return ["value"]

    assert await cache.get_or_load("events:all", 60.0, load, list) == ["value"]
    assert cache._guards == {}


@pytest.mark.asyncio
async def test_cancelled_waiter_releases_the_lock() -> None:
    cache = TTLCache()
    started = asyncio.Event()
    release = asyncio.Event()

    async def load() -> list[str]:
        started.set()
        await release.wait()
        return ["value"]

    holder = asyncio.create_task(cache.get_or_load("events:all", 60.0, load, list))
    await started.wait()
    blocked = asyncio.create_task(cache.get_or_load("events:all", 60.0, load, list))
    await asyncio.sleep(0)
    assert cache._guards["events:all"].waiters == 2

    blocked.cancel()
    with pytest.raises(asyncio.CancelledError):
        await blocked

    release.set()
    assert await holder == ["value"]
    assert cache._guards == {}


async def test_invalidation_during_load_does_not_recache_old_status():
    cache = TTLCache()
    started = asyncio.Event()
    release = asyncio.Event()

    async def load():
        started.set()
        await release.wait()
        return ["stale"]

    task = asyncio.create_task(cache.get_or_load("events:x", 10, load, list))
    await started.wait()
    cache.invalidate("events:")
    release.set()
    await task
    assert cache.get("events:x", list) is None


def test_entry_capacity_is_bounded():
    cache = TTLCache(capacity=2)
    for key in ("a", "b", "c"):
        cache.set(key, [], 10)
    assert set(cache._entries) == {"b", "c"}


def test_map_lookup_uses_newest_live_row_without_extending_ttl():
    cache = TTLCache()
    cache.set("events:1", {"a": {"id": "old"}}, 60)
    cache.set("events:2", {"a": {"id": "new"}}, 60)
    cache.set("events:3", {"a": {"id": "expired"}}, 0)
    cache.set("other", {"a": {"id": "other"}}, 60)
    row = cache.find_in_maps("events:", "a")
    assert row == {"id": "new"}
    row["id"] = "mutated"
    assert cache.find_in_maps("events:", "a") == {"id": "new"}
    cache.invalidate("events:")
    assert cache.find_in_maps("events:", "a") is None
