from __future__ import annotations

import time
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from conftest import EVENT_ID, GROUP_ID, MEMBER_ID, RECIPIENT_ID
from spond_assistant.errors import (
    ConfirmationRequiredError,
    NotFoundError,
    ReadOnlyError,
    UpstreamError,
)
from spond_assistant.service import ATTENDANCE_TTL, EVENTS_TTL, GROUPS_TTL, POSTS_TTL


@pytest.mark.asyncio
async def test_group_outputs_stable_ids_and_caches(service, client: AsyncMock) -> None:
    first = await service.groups()
    second = await service.groups()
    assert first[0].id == GROUP_ID
    assert first == second
    client.get_groups.assert_awaited_once()


@pytest.mark.asyncio
async def test_events_use_configured_group_and_member(service, client: AsyncMock) -> None:
    events = await service.events("CHILD-A", 7)
    assert events[0].id == EVENT_ID
    assert events[0].attendance is not None
    assert events[0].attendance.status == "unanswered"
    assert client.get_events.await_args.kwargs["group_id"] == GROUP_ID


@pytest.mark.asyncio
async def test_event_details_cached(service, client: AsyncMock) -> None:
    detail = await service.event(EVENT_ID)
    await service.event(EVENT_ID)
    assert detail.description == "Bring equipment"
    client.get_event.assert_awaited_once()


@pytest.mark.asyncio
async def test_unanswered_cached_separately(service, client: AsyncMock) -> None:
    result = await service.unanswered("child-a", 14)
    await service.unanswered("child-a", 14)
    assert [event.id for event in result] == [EVENT_ID]
    client.get_events.assert_awaited_once()


@pytest.mark.asyncio
async def test_search_does_not_require_person(service) -> None:
    result = await service.search("practice", 30)
    assert result[0].id == EVENT_ID
    assert result[0].attendance is None


@pytest.mark.asyncio
async def test_posts_use_stable_group_id(service, client: AsyncMock) -> None:
    posts = await service.posts("team-a", timedelta(days=1))
    assert posts[0].group_id == GROUP_ID
    assert posts[0].body == "Private post content"
    assert [c.kwargs for c in client.get_wall_posts.await_args_list] == [
        {"kind": "PLAIN", "limit": 50},
        {"kind": "POLL", "limit": 50},
    ]


@pytest.mark.asyncio
async def test_read_only_blocks_response_before_api(service, client: AsyncMock) -> None:
    with pytest.raises(ReadOnlyError):
        await service.respond(EVENT_ID, "child-a", accept=True, confirm=True)
    client.change_response.assert_not_awaited()


@pytest.mark.asyncio
async def test_read_only_blocks_message_before_api(service, client: AsyncMock) -> None:
    with pytest.raises(ReadOnlyError):
        await service.message("coach-a", "private text", confirm=True)
    client.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_confirmation_required_for_response(writable_service, client: AsyncMock) -> None:
    with pytest.raises(ConfirmationRequiredError):
        await writable_service.respond(EVENT_ID, "child-a", accept=True, confirm=False)
    client.change_response.assert_not_awaited()


@pytest.mark.asyncio
async def test_confirmation_required_for_message(writable_service, client: AsyncMock) -> None:
    with pytest.raises(ConfirmationRequiredError):
        await writable_service.message("coach-a", "private text", confirm=False)
    client.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_accept_uses_stable_member_and_invalidates_caches(
    writable_service, client: AsyncMock
) -> None:
    await writable_service.events("child-a", 7)
    await writable_service.unanswered("child-a", 7)
    result = await writable_service.respond(EVENT_ID, "child-a", accept=True, confirm=True)
    assert result.status == "accepted"
    client.change_response.assert_awaited_once_with(EVENT_ID, MEMBER_ID, {"accepted": "true"})
    assert all(
        not key.startswith(("events:", "event:", "attendance:"))
        for key in writable_service.cache._entries
    )


@pytest.mark.asyncio
async def test_decline_requires_upstream_confirmation(writable_service, client: AsyncMock) -> None:
    client.change_response.return_value = {"acceptedIds": [], "declinedIds": []}
    with pytest.raises(UpstreamError):
        await writable_service.respond(EVENT_ID, "child-a", accept=False, confirm=True)


@pytest.mark.asyncio
async def test_message_uses_stable_ids_and_exact_text(writable_service, client: AsyncMock) -> None:
    result = await writable_service.message("coach-a", "private text", confirm=True)
    assert result.status == "sent"
    client.send_message.assert_awaited_once_with(
        text="private text", user=RECIPIENT_ID, group_uid=GROUP_ID
    )


@pytest.mark.asyncio
async def test_invalid_inputs_are_bounded(service) -> None:
    with pytest.raises(NotFoundError):
        await service.events("child-a", 0)
    with pytest.raises(NotFoundError):
        await service.search("", 10)
    with pytest.raises(NotFoundError):
        await service.posts("team-a", timedelta(0))


def test_requested_cache_ttls_are_exact() -> None:
    assert GROUPS_TTL == 3600
    assert EVENTS_TTL == ATTENDANCE_TTL
    assert POSTS_TTL == 300
    assert ATTENDANCE_TTL == 120


@pytest.mark.asyncio
async def test_cache_expiration(service, client: AsyncMock) -> None:
    await service.groups()
    service.cache._entries["groups"].expires_at = time.monotonic() - 1
    await service.groups()
    assert client.get_groups.await_count == 2


@pytest.mark.asyncio
async def test_close_closes_sdk_session(service, client: AsyncMock) -> None:
    await service.close()
    client.clientsession.close.assert_awaited_once()
