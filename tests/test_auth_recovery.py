"""Run real SDK operations with only the aiohttp request transport replaced."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from spond_assistant.api import SafeSpondAPI, close_client
from spond_assistant.client import AssistantClient
from spond_assistant.errors import AuthenticationError, UpstreamError

CORE = "https://api.spond.com/core/v1/"
CHAT = "https://chat.spond.com/v1"
LOGIN = {"accessToken": {"token": "new-token"}}


@pytest.fixture
async def sdk(monkeypatch):
    http = AsyncMock()

    async def request(session, method, url, **kwargs):
        assert session.raise_for_status is True
        data = await http(method, url, **kwargs)
        if isinstance(data, int) and data >= 400:
            raise aiohttp.ClientResponseError(
                MagicMock(), (), status=data, message="private server message"
            )
        reply = MagicMock(status=data if isinstance(data, int) else 200)
        reply.__aenter__.return_value = reply
        reply.json = AsyncMock(return_value=data)
        return reply

    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    client = AssistantClient("test-user", "test-password")
    try:
        yield SafeSpondAPI(client, requests_per_second=1_000_000), client, http
    finally:
        await close_client(client)


@pytest.mark.parametrize("failure", [401, {"statusCode": 401, "message": "private"}])
async def test_expired_token_is_renewed_for_reads(sdk, failure):
    api, client, http = sdk
    original = client.clientsession
    client.token = "old-token"
    http.side_effect = [failure, LOGIN, [{"id": "A"}]]
    assert await api.call("groups", client.get_groups) == [{"id": "A"}]
    assert original.closed
    first, login, second = http.await_args_list
    assert first.kwargs["headers"]["Authorization"] == "Bearer old-token"
    assert login.args == ("POST", CORE + "auth2/login")
    assert second.kwargs["headers"]["Authorization"] == "Bearer new-token"


@pytest.mark.parametrize("rejected", [401, 403, {"error": "private login response"}])
async def test_rejected_login_pauses_and_then_recovers(sdk, monkeypatch, caplog, rejected):
    api, client, http = sdk
    now = 1000
    monkeypatch.setattr("spond_assistant.client.monotonic", lambda: now)
    http.side_effect = [rejected, LOGIN, []]
    failures = await asyncio.gather(
        *(api.call("groups", client.get_groups) for _ in range(3)), return_exceptions=True
    )
    assert all(isinstance(error, AuthenticationError) for error in failures)
    assert "private" not in str(failures) + caplog.text
    assert "test-password" not in caplog.text
    now += 899
    with pytest.raises(AuthenticationError, match="paused"):
        await api.call("groups", client.get_groups)
    with pytest.raises(AuthenticationError, match="paused"):
        await client.login()
    assert http.await_count == 1
    now += 1
    assert await api.call("groups", client.get_groups) == []
    assert http.await_count == 3


async def test_closed_session_and_transient_login_failure_can_recover(sdk, monkeypatch):
    api, client, http = sdk
    client.token = "old-token"
    await client.clientsession.close()
    monkeypatch.setattr(api, "_backoff", AsyncMock())
    http.side_effect = [503, LOGIN, []]
    assert await api.call("groups", client.get_groups) == []
    assert [call.args[0] for call in http.await_args_list] == ["POST", "POST", "GET"]
    assert http.await_args_list[-1].kwargs["headers"]["Authorization"] == "Bearer new-token"


async def test_rejected_renewal_stops_before_replaying_the_read(sdk):
    api, client, http = sdk
    client.token = "old-token"
    http.side_effect = [401, 401]
    with pytest.raises(AuthenticationError, match="15 minutes"):
        await api.call("groups", client.get_groups)
    with pytest.raises(AuthenticationError, match="paused"):
        await api.call("groups", client.get_groups)
    assert [call.args[0] for call in http.await_args_list] == ["GET", "POST"]


async def test_late_401_does_not_invalidate_the_replacement_token(sdk):
    api, client, http = sdk
    client.token = "old-token"
    both_sent = asyncio.Barrier(2)
    refreshed = asyncio.Event()

    async def respond(method, url, **kwargs):
        if method == "POST":
            return LOGIN
        if kwargs["headers"]["Authorization"] == "Bearer old-token":
            await both_sent.wait()
            if url.endswith("activities"):
                await refreshed.wait()
            return 401
        refreshed.set()
        return []

    http.side_effect = respond
    async with asyncio.timeout(2):
        assert await asyncio.gather(
            api.call("groups", client.get_groups),
            api.call("activities", lambda: client.get_activities(limit=10)),
        ) == [[], []]
    assert [call.args[0] for call in http.await_args_list] == ["GET", "GET", "POST", "GET", "GET"]


async def test_unauthorized_write_is_never_replayed(sdk):
    api, client, http = sdk
    client.token = "old-token"
    http.side_effect = [401, LOGIN, []]
    with pytest.raises(AuthenticationError):
        await api.call(
            "respond",
            lambda: client.change_response("event", "member", {"accepted": "true"}),
            retry_safe=False,
        )
    assert http.await_count == 1
    assert await api.call("groups", client.get_groups) == []
    assert [call.args[0] for call in http.await_args_list] == ["PUT", "POST", "GET"]


async def test_read_routes_only_exchange_chat_credentials_and_fetch(sdk):
    api, client, http = sdk
    client.token = "current"
    http.side_effect = [[], [], [], {"url": CHAT + "/", "auth": "chat-token"}, [], [{"id": "M"}]]
    for kind in ("PLAIN", "POLL"):
        await api.call("wall", lambda k=kind: client.get_wall_posts(kind=k, limit=50))
    await api.call("activities", lambda: client.get_activities(limit=30))
    await api.call("chats", lambda: client.get_chats(limit=20))
    messages = await api.call(
        "messages", lambda: client.get_chat_messages(chat_id="c/d?x", limit=10)
    )
    assert messages == [{"id": "M"}]
    assert [call.args for call in http.await_args_list] == [
        ("GET", CORE + "posts/"),
        ("GET", CORE + "posts/"),
        ("GET", CORE + "activities"),
        ("POST", CORE + "chat"),
        ("GET", CHAT + "/chats/"),
        ("GET", CHAT + "/chats/c%2Fd%3Fx/messages"),
    ]
    for index, kind in enumerate(("PLAIN", "POLL")):
        assert http.await_args_list[index].kwargs["params"] == {
            "type": kind,
            "max": "50",
            "includeComments": "true",
        }
    assert http.await_args_list[2].kwargs["params"] == {"max": "30"}
    for call, limit in zip(http.await_args_list[-2:], ("20", "10"), strict=True):
        assert call.kwargs["params"] == {"max": limit}
        assert call.kwargs["headers"] == {"auth": "chat-token"}
    assert all(call.kwargs["allow_redirects"] is False for call in http.await_args_list)


async def test_chat_401_renews_core_and_chat_credentials(sdk):
    api, client, http = sdk
    client.token = "old-token"
    http.side_effect = [
        {"url": CHAT, "auth": "old-chat"},
        401,
        LOGIN,
        {"url": CHAT, "auth": "new-chat"},
        [],
    ]
    assert await api.call("chats", lambda: client.get_chats(limit=10)) == []
    assert http.await_args_list[-1].kwargs["headers"] == {"auth": "new-chat"}


async def test_chat_login_can_report_expired_token_in_response_body(sdk):
    api, client, http = sdk
    client.token = "old-token"
    http.side_effect = [{"status": 401}, LOGIN, {"url": CHAT, "auth": "new-chat"}, []]
    assert await api.call("chats", lambda: client.get_chats(limit=10)) == []
    assert http.await_args_list[-1].kwargs["headers"] == {"auth": "new-chat"}


@pytest.mark.parametrize(
    "url", ["http://chat.spond.com", "https://spond.com.invalid", "https://user@chat.spond.com"]
)
async def test_untrusted_chat_origin_is_not_contacted(sdk, url):
    api, client, http = sdk
    client.token = "current"
    http.side_effect = [{"url": url, "auth": "private"}]
    with pytest.raises(UpstreamError):
        await api.call("chats", lambda: client.get_chats(limit=10))
    assert http.await_count == 1


async def test_redirect_is_not_treated_as_a_success(sdk):
    api, client, http = sdk
    client.token = "current"
    http.side_effect = [302]
    with pytest.raises(UpstreamError):
        await api.call("activities", lambda: client.get_activities(limit=10))
    assert http.await_count == 1
