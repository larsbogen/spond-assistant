from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from spond_assistant.api import SafeSpondAPI
from spond_assistant.errors import (
    AuthenticationError,
    PermissionDeniedError,
    RateLimitedError,
    UpstreamError,
    UpstreamTimeoutError,
)


class HTTPFailure(Exception):
    def __init__(self, status: int, retry_after: str | None = None) -> None:
        self.status = status
        self.headers = {"Retry-After": retry_after} if retry_after else {}


@pytest.fixture
def api(client: AsyncMock) -> SafeSpondAPI:
    return SafeSpondAPI(
        client,
        timeout=0.01,
        max_retries=2,
        requests_per_second=1_000_000,
    )


@pytest.mark.asyncio
async def test_401_is_safe_and_not_retried(api: SafeSpondAPI) -> None:
    operation = AsyncMock(side_effect=HTTPFailure(401))
    with pytest.raises(AuthenticationError, match="authentication failed"):
        await api.call("groups", operation)
    assert operation.await_count == 1


@pytest.mark.asyncio
async def test_403_is_safe_and_not_retried(api: SafeSpondAPI) -> None:
    operation = AsyncMock(side_effect=HTTPFailure(403))
    with pytest.raises(PermissionDeniedError, match="denied"):
        await api.call("groups", operation)
    assert operation.await_count == 1


@pytest.mark.asyncio
async def test_429_honors_bounded_retries(
    api: SafeSpondAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    operation = AsyncMock(side_effect=HTTPFailure(429, "0"))
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    with pytest.raises(RateLimitedError):
        await api.call("events", operation)
    assert operation.await_count == 3
    assert sleep.await_count >= 2


@pytest.mark.asyncio
async def test_timeout_is_bounded_and_normalized(api: SafeSpondAPI) -> None:
    async def too_slow() -> None:
        await asyncio.sleep(1)

    with pytest.raises(UpstreamTimeoutError):
        await api.call("event", too_slow)


@pytest.mark.asyncio
async def test_transient_failure_retries_then_succeeds(
    api: SafeSpondAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    operation = AsyncMock(side_effect=[ConnectionError(), {"ok": True}])
    monkeypatch.setattr(api, "_backoff", AsyncMock())
    assert await api.call("groups", operation) == {"ok": True}
    assert operation.await_count == 2


@pytest.mark.asyncio
async def test_non_transient_failure_is_not_retried(api: SafeSpondAPI) -> None:
    operation = AsyncMock(side_effect=ValueError("raw sensitive details"))
    with pytest.raises(UpstreamError, match="failed safely"):
        await api.call("groups", operation)
    assert operation.await_count == 1


@pytest.mark.asyncio
async def test_write_operation_is_never_retried(api: SafeSpondAPI) -> None:
    operation = AsyncMock(side_effect=ConnectionError())
    with pytest.raises(UpstreamError):
        await api.call("message", operation, retry_safe=False)
    assert operation.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "error_type"),
    [
        ({"status": 401, "error": "private"}, AuthenticationError),
        ({"statusCode": 403, "message": "private"}, PermissionDeniedError),
        ({"status": 429, "retryAfter": 0}, RateLimitedError),
    ],
)
async def test_error_payload_statuses_are_normalized(
    api: SafeSpondAPI,
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, object],
    error_type: type[Exception],
) -> None:
    operation = AsyncMock(return_value=payload)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    with pytest.raises(error_type):
        await api.call("events", operation)
