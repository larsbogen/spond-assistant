"""Rate-limited, timeout-bounded access to the unofficial Spond client."""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Protocol, TypeVar, cast

from .errors import (
    AuthenticationError,
    PermissionDeniedError,
    RateLimitedError,
    UpstreamError,
    UpstreamTimeoutError,
)


def _resolve_auth_errors() -> tuple[type[BaseException], ...]:
    """Treat the SDK's own auth failure as authentication, when it is importable."""
    try:
        from spond import AuthenticationError
    except ImportError:  # pragma: no cover - dependency is installed in production
        return ()
    return (AuthenticationError,)


_AUTH_ERRORS: tuple[type[BaseException], ...] = _resolve_auth_errors()

logger = logging.getLogger(__name__)
T = TypeVar("T")


class SpondClient(Protocol):
    """Minimal structural surface covering only the SDK calls this package makes."""

    clientsession: Any

    def get_groups(self) -> Awaitable[Any]: ...

    def get_events(
        self,
        *,
        group_id: str | None = ...,
        max_start: datetime | None = ...,
        max_events: int = ...,
        min_start: datetime | None = ...,
    ) -> Awaitable[Any]: ...

    def get_event(self, uid: str) -> Awaitable[Any]: ...

    def get_posts(
        self,
        *,
        group_id: str | None = ...,
        max_posts: int = ...,
        include_comments: bool = ...,
    ) -> Awaitable[Any]: ...

    def change_response(self, uid: str, user: str, payload: dict[str, Any]) -> Awaitable[Any]: ...

    def send_message(
        self,
        *,
        text: str,
        user: str | None = ...,
        group_uid: str | None = ...,
    ) -> Awaitable[Any]: ...


class AsyncRateLimiter:
    """Simple process-local limiter that spaces requests evenly."""

    def __init__(self, requests_per_second: float) -> None:
        self._interval = 1.0 / requests_per_second
        self._next_allowed = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            delay = max(0.0, self._next_allowed - now)
            if delay:
                await asyncio.sleep(delay)
            self._next_allowed = max(now, self._next_allowed) + self._interval


class SafeSpondAPI:
    """Applies one resilience policy to every SDK call."""

    def __init__(
        self,
        client: SpondClient,
        *,
        timeout: float = 20.0,
        max_retries: int = 2,
        requests_per_second: float = 2.0,
    ) -> None:
        self.client = client
        self.timeout = timeout
        self.max_retries = max_retries
        self.rate_limiter = AsyncRateLimiter(requests_per_second)

    async def call(
        self,
        operation: str,
        function: Callable[[], Awaitable[T]],
        *,
        retry_safe: bool = True,
    ) -> T:
        attempts = self.max_retries + 1 if retry_safe else 1
        started = time.monotonic()
        for attempt in range(1, attempts + 1):
            await self.rate_limiter.acquire()
            try:
                result = await asyncio.wait_for(function(), timeout=self.timeout)
                _raise_for_error_result(result)
                logger.info(
                    "spond_api_call",
                    extra={
                        "operation": operation,
                        "status": "ok",
                        "attempt": attempt,
                        "duration_ms": int((time.monotonic() - started) * 1000),
                    },
                )
                return result
            except TimeoutError as exc:
                if attempt == attempts:
                    self._log_failure(operation, "timeout", attempt, started)
                    raise UpstreamTimeoutError("Spond request timed out.") from exc
                await self._backoff(attempt)
            except Exception as exc:
                status = _status_code(exc)
                if isinstance(exc, _AUTH_ERRORS) or status == 401:
                    self._log_failure(operation, "unauthorized", attempt, started)
                    raise AuthenticationError("Spond authentication failed.") from exc
                if status == 403:
                    self._log_failure(operation, "forbidden", attempt, started)
                    raise PermissionDeniedError("Spond denied this operation.") from exc
                if status == 429:
                    if attempt == attempts:
                        self._log_failure(operation, "rate_limited", attempt, started)
                        raise RateLimitedError("Spond rate limit reached; retry later.") from exc
                    await asyncio.sleep(_retry_after(exc, attempt))
                    continue
                if not _is_transient(exc) or attempt == attempts:
                    self._log_failure(operation, "upstream_error", attempt, started)
                    raise UpstreamError("Spond request failed safely.") from exc
                await self._backoff(attempt)
        raise AssertionError("unreachable")

    def _log_failure(self, operation: str, status: str, attempt: int, started: float) -> None:
        logger.warning(
            "spond_api_call",
            extra={
                "operation": operation,
                "status": status,
                "attempt": attempt,
                "duration_ms": int((time.monotonic() - started) * 1000),
            },
        )

    @staticmethod
    async def _backoff(attempt: int) -> None:
        await asyncio.sleep(_capped_backoff(0.2, attempt) + random.uniform(0, 0.1))


async def close_client(client: SpondClient) -> None:
    session = getattr(client, "clientsession", None)
    if session is not None and not getattr(session, "closed", False):
        await session.close()


class _APIStatusError(Exception):
    def __init__(self, status: int, retry_after: str | None = None) -> None:
        self.status = status
        self.headers = {"Retry-After": retry_after} if retry_after else {}


def _raise_for_error_result(result: object) -> None:
    """Normalize SDK error dictionaries without surfacing response content."""
    if not isinstance(result, dict):
        return
    data = cast(dict[str, Any], result)
    status = data.get("status") or data.get("statusCode")
    if not isinstance(status, int) or not 400 <= status <= 599:
        return
    retry_after = data.get("retryAfter")
    raise _APIStatusError(
        status,
        str(retry_after) if isinstance(retry_after, (str, int, float)) else None,
    )


def _status_code(exc: Exception) -> int | None:
    status = getattr(exc, "status", None) or getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    # The pinned SDK discards headers and raises ValueError for event/post lists.
    # Extract only the status prefix. The rest can contain private response data.
    if isinstance(exc, ValueError):
        match = re.match(r"Request failed with status ([45][0-9]{2}):", str(exc))
        if match:
            return int(match[1])
    return None


def _capped_backoff(base: float, attempt: int, *, cap: float = 2.0) -> float:
    return min(cap, base * float(2 ** (attempt - 1)))


def _retry_after(exc: Exception, attempt: int) -> float:
    headers = getattr(exc, "headers", None)
    value = headers.get("Retry-After") if headers and hasattr(headers, "get") else None
    if not isinstance(value, (str, int, float)):
        return _capped_backoff(0.5, attempt)
    try:
        return min(5.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return _capped_backoff(0.5, attempt)


def _is_transient(exc: Exception) -> bool:
    status = _status_code(exc)
    return isinstance(exc, (ConnectionError, OSError)) or (status is not None and status >= 500)
