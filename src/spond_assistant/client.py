"""Adapt SDK authentication and supply read-only endpoints missing from Spond 1.2.1."""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import Any, Literal, cast
from urllib.parse import quote, urlsplit

import aiohttp
from spond import AuthenticationError as LoginRejected
from spond.spond import Spond

from .errors import AuthenticationError

LOGIN_PAUSE = 15 * 60


class SpondHTTPError(Exception):
    """Expose HTTP status and retry hints without including bodies or URLs."""

    def __init__(self, status: int, retry_after: str | None = None) -> None:
        self.status = status
        self.headers = {"Retry-After": retry_after} if retry_after else {}

    @classmethod
    def check_result(cls, result: object) -> None:
        """Normalize SDK error dictionaries without surfacing response content."""
        if not isinstance(result, dict):
            return
        data = cast(dict[str, Any], result)
        status = data.get("status") or data.get("statusCode")
        if not isinstance(status, int) or not 400 <= status <= 599:
            return
        retry_after = data.get("retryAfter")
        raise cls(status, str(retry_after) if isinstance(retry_after, (str, int, float)) else None)


async def _json(response: aiohttp.ClientResponse) -> Any:
    if response.status != 200:
        raise SpondHTTPError(response.status, response.headers.get("Retry-After"))
    return await response.json()


class AssistantClient(Spond):  # type: ignore[misc]  # SDK ships no py.typed marker
    clientsession: aiohttp.ClientSession
    token: str | None

    # Spond 1.2.1 formats every bound as midnight. All bounds are UTC.
    _DT_FORMAT = "%Y-%m-%dT%H:%M:%S.000Z"

    def __init__(self, username: str, password: str) -> None:
        super().__init__(username, password)
        self._login_lock = asyncio.Lock()
        self._generation = 0
        self._retry_login_at = 0.0
        self._read_chat: tuple[str, str] | None = None

    def invalidate_login(self, generation: int) -> None:
        # A late 401 must not discard a newer token obtained by another reader.
        if generation == self._generation:
            self._generation += 1
            self.token = None
            self._chat_url = self._auth = None
            self._read_chat = None

    async def login(self) -> None:
        # Nested SDK operations must respect the same lock and rejection pause.
        await self.ensure_login()

    async def ensure_login(self) -> int:
        """Authenticate before SDK decorators can close the session on rejection."""
        async with self._login_lock:
            if monotonic() < self._retry_login_at:
                raise AuthenticationError("Spond login paused after rejection. Try again later.")
            session = self.clientsession
            if session.closed:
                self.invalidate_login(self._generation)
            # Some SDK methods parse JSON without checking the HTTP status first.
            if session.closed or not session.raise_for_status:
                await session.close()
                self.clientsession = aiohttp.ClientSession(raise_for_status=True)
            if not self.token:
                try:
                    await super().login()
                except (LoginRejected, aiohttp.ClientResponseError) as exc:
                    if isinstance(exc, aiohttp.ClientResponseError) and exc.status not in {
                        400,
                        401,
                        403,
                    }:
                        raise
                    self._retry_login_at = monotonic() + LOGIN_PAUSE
                    raise AuthenticationError(
                        "Spond authentication failed. Login paused for 15 minutes."
                    ) from None
            return self._generation

    async def _chat_credentials(self) -> tuple[str, str]:
        """Exchange credentials only. No chat read receipts or message writes."""
        async with self._login_lock:
            if self._read_chat is None:
                if not self.token:
                    raise SpondHTTPError(401)
                generation = self._generation
                async with self.clientsession.post(
                    f"{self.api_url}chat",
                    headers={"Authorization": f"Bearer {self.token}"},
                    allow_redirects=False,
                ) as response:
                    data = await _json(response)
                SpondHTTPError.check_result(data)
                url, auth = data["url"], data["auth"]
                if not isinstance(url, str) or not isinstance(auth, str) or not auth:
                    raise ValueError("Invalid chat credentials.")
                parsed = urlsplit(url)
                host = parsed.hostname or ""
                if (
                    parsed.scheme != "https"
                    or (host != "spond.com" and not host.endswith(".spond.com"))
                    or parsed.username is not None
                    or parsed.port not in {None, 443}
                    or parsed.query
                    or parsed.fragment
                ):
                    raise ValueError("Invalid chat endpoint.")
                if generation != self._generation:
                    raise SpondHTTPError(401)
                self._read_chat = url.rstrip("/"), auth
            return self._read_chat

    async def _get(
        self, path: str, params: dict[str, str] | None = None, *, chat: bool = False
    ) -> Any:
        if not self.token:
            await self.ensure_login()
        if chat:
            base_url, auth = await self._chat_credentials()
            url, headers = f"{base_url}/{path}", {"auth": auth}
        else:
            url, headers = f"{self.api_url}{path}", {"Authorization": f"Bearer {self.token}"}
        async with self.clientsession.get(
            url, headers=headers, params=params, allow_redirects=False
        ) as response:
            return await _json(response)

    async def get_event(self, uid: str) -> dict[str, Any]:
        # SDK get_event only searches the last group/window loaded into self.events.
        return cast(dict[str, Any], await self._get(f"sponds/{quote(uid, safe='')}"))

    async def get_wall_posts(self, *, kind: Literal["PLAIN", "POLL"], limit: int) -> Any:
        # groupId can omit newer posts. The service filters the combined feed locally.
        return await self._get(
            "posts/", {"type": kind, "max": str(limit), "includeComments": "true"}
        )

    async def get_activities(self, *, limit: int) -> Any:
        return await self._get("activities", {"max": str(limit)})

    async def get_chats(self, *, limit: int) -> Any:
        return await self._get("chats/", {"max": str(limit)}, chat=True)

    async def get_chat_messages(self, *, chat_id: str, limit: int) -> Any:
        if not chat_id.strip() or chat_id in {".", ".."}:
            raise ValueError("Invalid chat ID.")
        return await self._get(
            f"chats/{quote(chat_id, safe='')}/messages", {"max": str(limit)}, chat=True
        )
