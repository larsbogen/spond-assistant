"""Fetch one Spond storage object without sharing the account's session or cookies."""

from __future__ import annotations

import asyncio
import re
from contextlib import aclosing
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from .errors import UpstreamError, UpstreamTimeoutError

MAX_BYTES = 20 * 1024 * 1024
MAX_REDIRECTS = 3
_REDIRECTS = {301, 302, 303, 307, 308}


def _resolve(value: str, base: httpx.URL | None = None) -> httpx.URL | None:
    # Check the original reference before either URL parser can normalize dot segments.
    if not value or not value.isprintable() or re.search(r"[\s\\#]|%(?![\da-fA-F]{2})", value):
        return None
    try:
        ref = urlsplit(value)
        if value.startswith("//") and not ref.netloc:
            return None
        if ref.netloc and ref.netloc.lower() not in {"spond.com", "spond.com:443"}:
            return None
        if ref.scheme and (ref.scheme != "https" or not ref.netloc):
            return None
        if ref.path:
            for segment in ref.path.removeprefix("/").split("/"):
                decoded = unquote(segment, errors="strict")
                if (
                    decoded.strip() in {"", ".", ".."}
                    or not decoded.isprintable()
                    or re.search(r"[/\\?#;]|%[\da-fA-F]{2}", decoded)
                ):
                    return None
        target = httpx.URL(urljoin(str(base), value) if base else value)
    except (ValueError, httpx.InvalidURL):
        return None
    if (
        target.scheme != "https"
        or target.host != "spond.com"
        or target.port not in (None, 443)
        or target.userinfo
        or not target.raw_path.startswith(b"/storage/")
    ):
        return None
    return target


def trusted_url(url: str) -> bool:
    return _resolve(url) is not None


async def _body(response: httpx.Response) -> bytes:
    if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
        raise UpstreamError("Spond sendte en komprimert fil som ikke kan leses trygt.")
    length = response.headers.get("content-length")
    if length is not None and not re.fullmatch(r"[0-9]{1,20}", length):
        raise UpstreamError("Spond oppga en ugyldig filstørrelse.")
    limit_error = "Vedlegget er større enn 20 MiB."
    if length is not None and int(length) > MAX_BYTES:
        raise UpstreamError(limit_error)
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(data) + len(chunk) > MAX_BYTES:
            raise UpstreamError(limit_error)
        data.extend(chunk)
    if length is not None and len(data) != int(length):
        raise UpstreamError("Hele vedlegget kunne ikke hentes.")
    return bytes(data)


async def download(url: str, *, timeout: float) -> bytes:
    """One time budget for every hop, including the streamed body."""
    target = _resolve(url)
    if target is None:
        raise UpstreamError("Vedlegget har ingen godkjent Spond-adresse.")
    try:
        # A bare transport avoids automatic redirects, URL logging and cookie persistence.
        async with asyncio.timeout(timeout), httpx.AsyncHTTPTransport(trust_env=False) as transport:
            for _ in range(MAX_REDIRECTS + 1):
                request = httpx.Request("GET", target, headers={"Accept-Encoding": "identity"})
                async with aclosing(await transport.handle_async_request(request)) as response:
                    if response.status_code == 200:
                        return await _body(response)
                    if response.status_code not in _REDIRECTS:
                        raise UpstreamError("Spond kunne ikke levere vedlegget.")
                    locations = response.headers.get_list("location")
                    redirect = _resolve(locations[0], target) if len(locations) == 1 else None
                    if redirect is None:
                        raise UpstreamError("Vedlegget ble omdirigert til en ugyldig adresse.")
                    target = redirect
    except (TimeoutError, httpx.TimeoutException):
        raise UpstreamTimeoutError("Tidsfristen for nedlasting av vedlegget er utløpt.") from None
    except (httpx.HTTPError, OSError, ValueError):
        raise UpstreamError("Kunne ikke laste ned vedlegget fra Spond.") from None
    raise UpstreamError("For mange omdirigeringer ved nedlasting av vedlegget.")
