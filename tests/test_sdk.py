"""Exercise real SDK methods with only the HTTP session replaced."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from spond_assistant.api import SafeSpondAPI
from spond_assistant.client import AssistantClient
from spond_assistant.config import FamilyConfig
from spond_assistant.errors import (
    AuthenticationError,
    ConfigurationError,
    IncompleteResultsError,
    PermissionDeniedError,
    RateLimitedError,
    UnconfirmedWriteError,
    UpstreamError,
)
from spond_assistant.service import SpondService
from spond_assistant.windows import Window

NOW = datetime(2026, 12, 29, 14, 30, tzinfo=UTC)


def response(data, status=200):
    result = MagicMock()
    result.__aenter__.return_value = result
    result.ok = status < 400
    result.status = status
    result.text = AsyncMock(return_value="private response")
    result.json = AsyncMock(return_value=data)
    return result


@pytest.fixture
async def sdk(monkeypatch):
    session = MagicMock(closed=False, raise_for_status=True)
    monkeypatch.setattr("spond.base.aiohttp.ClientSession", lambda **kwargs: session)
    client = AssistantClient("test", "test")
    client.token = "test"
    family = FamilyConfig.model_validate(
        {
            "groups": {"a": {"id": "A", "label": "Team A"}, "b": {"id": "B", "label": "Team B"}},
            "people": {
                "child": {"member_id": "M", "group_ids": ["A", "B"], "member_ids": {"B": "N"}}
            },
        }
    )
    api = SafeSpondAPI(client, requests_per_second=1_000_000)
    return SpondService(api, family, clock=lambda: NOW), session


def event(key, start, member="M"):
    return {
        "id": key,
        "startTimestamp": start.isoformat(),
        "endTimestamp": (start + timedelta(hours=2)).isoformat(),
        "responses": {"unansweredIds": [member]},
    }


async def test_group_switch_and_exact_window(sdk):
    service, session = sdk
    first = event("first", NOW + timedelta(seconds=1))
    last = event("last", NOW + timedelta(days=7, seconds=-1), "N")
    session.get.side_effect = [
        response([event("past", NOW - timedelta(seconds=1)), first]),
        response([last, event("outside", NOW + timedelta(days=7))]),
        response(first),
    ]
    rows = await service.unanswered("child", 7)
    assert [e.id for e in rows] == ["first", "last"]
    assert [e.group_name for e in rows] == ["Team A", "Team B"]
    assert rows[0].model_dump(mode="json")["start"] == "2026-12-29T15:30:01+01:00"
    assert (await service.event("first")).id == "first"
    assert session.get.call_count == 2
    service.cache.clear()
    assert (await service.event("first")).id == "first"
    assert session.get.call_args.args[0].endswith("/sponds/first")
    params = session.get.call_args_list[0].kwargs["params"]
    assert params["max"] == "100" and "maxStartTimestamp" in params
    assert "maxEndTimestamp" not in params


async def test_event_id_must_match(sdk):
    service, session = sdk
    session.get.return_value = response(event("wrong", NOW))
    with pytest.raises(UpstreamError, match="different"):
        await service.event("first")


@pytest.mark.parametrize(
    ("start", "hours"),
    [
        (datetime(2026, 3, 28, 12, tzinfo=UTC), 23),
        (datetime(2026, 10, 24, 12, tzinfo=UTC), 25),
    ],
)
def test_calendar_day_uses_oslo_wall_time(start, hours):
    window = Window.upcoming(start, 1)
    assert window.stop - window.start == timedelta(hours=hours)


async def test_sdk_splits_and_deduplicates_on_inclusive_boundaries(sdk):
    service, session = sdk
    rows = [event(str(i), NOW + timedelta(minutes=i * 5)) for i in range(120)]

    def get(url, *, params, headers):
        start = datetime.fromisoformat(params["minStartTimestamp"])
        stop = datetime.fromisoformat(params["maxStartTimestamp"])
        matched = [r for r in rows if start <= datetime.fromisoformat(r["startTimestamp"]) <= stop]
        return response(matched[: int(params["max"])])

    session.get.side_effect = get
    result = await service.upcoming(days=1, group="a")
    assert [e.id for e in result] == [str(i) for i in range(120)]
    assert session.get.call_count > 1
    assert any(
        "T12:00:" in c.kwargs["params"]["maxStartTimestamp"] for c in session.get.call_args_list
    )


async def test_saturated_query_does_not_claim_complete_results(sdk):
    service, session = sdk
    session.get.return_value = response([event(str(i), NOW) for i in range(100)])
    with pytest.raises(IncompleteResultsError, match="incomplete"):
        await service.family_events()
    assert session.get.call_count <= 64
    assert not service.cache._entries


@pytest.mark.parametrize(
    ("status", "exception", "attempts"),
    [
        (401, AuthenticationError, 2),
        (403, PermissionDeniedError, 1),
        (429, RateLimitedError, 3),
        (503, UpstreamError, 3),
    ],
)
async def test_sdk_http_errors_preserve_status_without_body(
    sdk, monkeypatch, status, exception, attempts
):
    service, session = sdk
    session.get.return_value = response({}, status)
    session.post.return_value = response({"accessToken": {"token": "renewed"}})
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    with pytest.raises(exception) as error:
        await service.family_events()
    assert session.get.call_count == attempts
    assert "private" not in str(error.value)


async def test_group_specific_member_for_confirmed_response(sdk):
    service, session = sdk
    service.read_only = False
    session.get.return_value = response({**event("e", NOW + timedelta(days=1)), "groupId": "B"})
    session.put.return_value = response({"acceptedIds": ["N"]})
    await service.respond("e", "child", accept=True, confirm=True)
    assert session.put.call_args.args[0].endswith("/sponds/e/responses/N")
    session.get.return_value = response({**event("e", NOW), "groupId": "C"})
    with pytest.raises(ConfigurationError, match="determine"):
        await service.respond("e", "child", accept=False, confirm=True)
    assert session.put.call_count == 1


@pytest.mark.parametrize(
    "payload", [{}, {"id": " "}, {"status": 500, "id": "bad"}, None, {"error": "no", "id": "err"}]
)
async def test_message_ambiguous_result_never_retried(writable_service, client, payload):
    client.send_message.return_value = payload
    with pytest.raises(UnconfirmedWriteError, match="Check Spond"):
        await writable_service.message("coach-a", "private", confirm=True)
    client.send_message.assert_awaited_once()


async def test_writes_timeout_clears_old_status_and_warns(writable_service, client):
    await writable_service.unanswered("child-a", 7)
    client.change_response.side_effect = TimeoutError()
    with pytest.raises(UnconfirmedWriteError):
        await writable_service.respond("e", "child-a", accept=True, confirm=True)
    await writable_service.unanswered("child-a", 7)
    assert client.get_events.await_count == 2
    client.change_response.assert_awaited_once()
