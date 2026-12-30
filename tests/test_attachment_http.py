"""Offline, streamed storage responses. No Spond session or actual file required."""

import asyncio
import logging

import httpx
import pytest

from spond_assistant import attachment_http
from spond_assistant.errors import UpstreamError, UpstreamTimeoutError

URL = "https://spond.com/storage/upload/ABC/Terminliste%20h%C3%B8st.pdf?sig=private"


@pytest.fixture
def storage(monkeypatch):
    requests, replies = [], []

    def handle(request):
        requests.append(request)
        response = replies.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def transport(**options):
        assert options == {"trust_env": False}
        return httpx.MockTransport(handle)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)
    return requests, replies


@pytest.mark.parametrize(
    "url",
    [
        "http://spond.com/storage/a",
        "https://spond.com.invalid/storage/a",
        "https://api.spond.com/storage/a",
        "https://spond.com:8443/storage/a",
        "https://spond.com@other.test/storage/a",
        "https://user@spond.com/storage/a",
        "https://@spond.com/storage/a",
        "file:///storage/a",
        "//spond.com/storage/a",
        "https://spond.com/other/a",
        "https://spond.com/%73torage/a",
        "https://spond.com/storage/",
        "https://spond.com/storage//a",
        "https://spond.com/storage/a#fragment",
        "https://spond.com/storage/a/../b",
        "https://spond.com/storage/%2e%2e/b",
        "https://spond.com/storage/%252e%252e/b",
        "https://spond.com/storage/a%2Fb",
        "https://spond.com/storage/a%5Cb",
        "https://spond.com/storage/a\\b",
        "https://spond.com/storage/a%00b",
        "https://spond.com/storage/a\nb",
        "https://spond.com/storage/%FF",
        "https://spond.com/storage/%invalid",
    ],
)
async def test_bad_addresses_never_make_a_request(storage, url):
    assert not attachment_http.trusted_url(url)
    with pytest.raises(UpstreamError):
        await attachment_http.download(url, timeout=1)
    assert not storage[0]


async def test_get_only_no_cookies_credentials_or_request_logging(storage, caplog):
    requests, replies = storage
    caplog.set_level(logging.DEBUG)
    replies.extend(
        [
            httpx.Response(302, headers={"location": "next.pdf", "set-cookie": "secret=private"}),
            httpx.Response(307, headers={"location": "https://spond.com:443/storage/final.pdf"}),
            httpx.Response(200, content=b"document"),
        ]
    )
    assert attachment_http.trusted_url(URL)
    assert await attachment_http.download(URL, timeout=1) == b"document"
    assert [request.url.path for request in requests] == [
        "/storage/upload/ABC/Terminliste høst.pdf",
        "/storage/upload/ABC/next.pdf",
        "/storage/final.pdf",
    ]
    for request in requests:
        assert request.method == "GET"
        assert dict(request.headers) == {"host": "spond.com", "accept-encoding": "identity"}
    assert "private" not in caplog.text and "storage" not in caplog.text


@pytest.mark.parametrize(
    "target",
    [
        "",
        "//other.test/storage/file",
        "///storage/file",
        "/admin",
        "../next.pdf",
        "/storage/%2e%2e/a",
        "http://spond.com/storage/a",
        "https://other.test/storage/file",
    ],
)
async def test_redirect_validated_before_following(storage, target):
    requests, replies = storage
    replies.append(httpx.Response(302, headers={"location": target}))
    with pytest.raises(UpstreamError, match="omdirigert"):
        await attachment_http.download(URL, timeout=1)
    assert len(requests) == 1


async def test_redirect_limit(storage):
    requests, replies = storage
    replies.extend(httpx.Response(303, headers={"location": URL}) for _ in range(4))
    with pytest.raises(UpstreamError, match="For mange"):
        await attachment_http.download(URL, timeout=1)
    assert len(requests) == 4


class Stream(httpx.AsyncByteStream):
    def __init__(self, *chunks, stall=False):
        self.chunks = chunks
        self.stall = stall
        self.count = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.count += 1
            yield chunk
        if self.stall:
            await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


@pytest.mark.parametrize(
    "headers",
    [
        {"content-length": str(20 * 1024 * 1024 + 1)},
        {"content-length": "-1"},
        {"content-encoding": "gzip"},
        {"content-encoding": "identity, gzip"},
    ],
)
async def test_size_and_encoding_checked_before_reading(storage, headers):
    stream = Stream(b"private")
    storage[1].append(httpx.Response(200, headers=headers, stream=stream))
    with pytest.raises(UpstreamError):
        await attachment_http.download(URL, timeout=1)
    assert stream.count == 0 and stream.closed


@pytest.mark.parametrize("headers", [{}, {"content-length": "5"}])
async def test_stream_bound_even_for_inaccurate_length(storage, monkeypatch, headers):
    assert attachment_http.MAX_BYTES == 20 * 1024 * 1024
    monkeypatch.setattr(attachment_http, "MAX_BYTES", 5)
    stream = Stream(b"abc", b"def", b"more")
    storage[1].extend(
        [
            httpx.Response(200, stream=Stream(b"abc", b"de"), headers=headers),
            httpx.Response(200, stream=stream, headers=headers),
        ]
    )
    assert await attachment_http.download(URL, timeout=1) == b"abcde"
    with pytest.raises(UpstreamError, match="20 MiB"):
        await attachment_http.download(URL, timeout=1)
    assert stream.count == 2 and stream.closed


async def test_deadline_includes_redirect_and_body(storage):
    stream = Stream(b"abc", stall=True)
    storage[1].extend(
        [
            httpx.Response(301, headers={"location": "/storage/doc.pdf"}),
            httpx.Response(200, stream=stream),
        ]
    )
    async with asyncio.timeout(2):
        with pytest.raises(UpstreamTimeoutError):
            await attachment_http.download(URL, timeout=0.01)
    assert stream.closed and stream.count == 1


@pytest.mark.parametrize(
    "reply",
    [
        httpx.ConnectError(URL),
        httpx.ReadTimeout(URL),
        httpx.Response(403, content=b"private"),
        httpx.Response(206, content=b"private"),
        httpx.Response(200, content=b"private", headers={"content-length": "8"}),
    ],
)
async def test_no_raw_error_details(storage, reply, caplog):
    storage[1].append(reply)
    with pytest.raises((UpstreamError, UpstreamTimeoutError)) as failure:
        await attachment_http.download(URL, timeout=1)
    assert "private" not in str(failure.value) + caplog.text
    assert failure.value.__cause__ is None
