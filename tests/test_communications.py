from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, call

import pytest

from conftest import GROUP_ID
from spond_assistant.api import SafeSpondAPI
from spond_assistant.cache import TTLCache
from spond_assistant.communications import Communications
from spond_assistant.config import FamilyConfig
from spond_assistant.errors import (
    AuthenticationError,
    ConfigurationError,
    NotFoundError,
    UpstreamError,
)
from spond_assistant.models import FeedResult

SINCE = datetime(2026, 12, 2, 10, tzinfo=UTC)
NOW = (SINCE + timedelta(hours=1)).isoformat()
OLD = (SINCE - timedelta(seconds=1)).isoformat()
CHAT = {"id": "TEAM_CHAT", "type": "GROUP", "groupId": GROUP_ID, "newestTimestamp": NOW}
ACTIVITY = {
    "type": "new_post",
    "group": {"id": GROUP_ID, "name": "private group name"},
    "timestamp": NOW,
    "user": {"id": "private_profile", "name": "private name"},
    "post": {"id": "POST_1"},
}


@pytest.fixture
def communications(client: AsyncMock, family: FamilyConfig) -> Communications:
    family = FamilyConfig.model_validate(
        {"groups": {**family.groups, "team-b": {"id": "SECOND", "label": "Team B"}}}
    )
    api = SafeSpondAPI(client, max_retries=0, requests_per_second=1_000_000)
    return Communications(api, TTLCache(), family)


async def test_notifications_filter_scope_cutoff_noise_and_duplicates(
    communications: Communications, client: AsyncMock
) -> None:
    client.get_activities.return_value = [
        {**ACTIVITY, "id": "EARLIER", "timestamp": SINCE.isoformat()},
        {**ACTIVITY, "id": "OLD", "timestamp": OLD},
        {**ACTIVITY, "id": "LATEST"},
        {**ACTIVITY, "id": "OTHER", "group": {"id": "SECOND"}},
        {**ACTIVITY, "id": "UNKNOWN", "group": {"id": "UNKNOWN"}},
        {**ACTIVITY, "id": "CONFLICT", "groupId": "UNKNOWN"},
        {**ACTIVITY, "id": "REACTION", "type": "post_reaction"},
        {**ACTIVITY, "id": "UNDATED", "timestamp": "invalid"},
        {**ACTIVITY, "id": "OTHER_AUTHOR", "user": {"id": "private_other"}},
    ]
    result = await communications.updates(SINCE, "TEAM-A")
    client.get_activities.assert_awaited_once_with(limit=100)
    client.get_chats.assert_not_awaited()
    assert [item.id for item in result.items] == ["LATEST", "OTHER_AUTHOR"]
    assert result.items[0].text == "Nytt innlegg (2 varsler)"
    assert result.items[0].group_name == "Team A"
    assert "private" not in result.model_dump_json()
    assert len(result.warnings) == 1 and "tidspunkt" in result.warnings[0]
    all_groups = await communications.updates(SINCE)
    assert {item.group_id for item in all_groups.items} == {GROUP_ID, "SECOND"}


async def test_reminders_event_details_and_distinct_replies(
    communications: Communications, client: AsyncMock
) -> None:
    client.get_activities.return_value = [
        {**ACTIVITY, "type": "nag", "timestamp": SINCE.isoformat()},
        {**ACTIVITY, "type": "comment", "comment": {"id": "C1", "text": "Blå drakt"}},
        {
            **ACTIVITY,
            "type": "comment",
            "comment": {"id": "C2", "parentId": "C1", "text": "Husk sko"},
        },
        {
            **ACTIVITY,
            "type": "cancel_event",
            "post": None,
            "spond": {"id": "E1", "heading": "Trening"},
        },
    ]
    result = await communications.updates(SINCE)
    assert not result.warnings
    first, second, event, reminder = result.items
    assert first.id == "C1" and second.id == "C2"
    assert second.parent_id == first.id
    assert first.kind == second.kind == "comment" and "Husk sko" in second.text
    assert event.event_id == "E1" and event.text == "Avlyst aktivitet: Trening"
    assert reminder.kind == "reminder" and reminder.post_id == "POST_1"


async def test_only_mentions_in_verified_group_chats(
    communications: Communications, client: AsyncMock
) -> None:
    client.get_chats.return_value = [
        CHAT,
        {**CHAT, "id": "DM", "type": "DM"},
        {**CHAT, "id": "OTHER", "groupId": "SECOND"},
    ]
    client.get_activities.return_value = [
        {**ACTIVITY, "type": "chat_mention", "post": None, "chat": {"id": key}}
        for key in ["DM", "TEAM_CHAT", "UNKNOWN", "OTHER"]
    ] + [
        {**ACTIVITY, "type": "chat_mention", "chat": {"id": "TEAM_CHAT", "type": "DM"}},
        {**ACTIVITY, "type": "comment", "comment": {"groupId": "SECOND", "text": "private"}},
    ]
    result = await communications.updates(SINCE)
    assert [item.chat_id for item in result.items] == ["TEAM_CHAT"]
    client.get_chats.assert_awaited_once_with(limit=20)
    client.get_chat_messages.assert_not_awaited()


async def test_missing_chat_index_preserves_other_notifications_and_exposes_cap(
    communications: Communications, client: AsyncMock
) -> None:
    client.get_chats.side_effect = RuntimeError("private")
    client.get_activities.return_value = [ACTIVITY] * 99 + [
        {**ACTIVITY, "type": "chat_mention", "chat": {"id": "UNKNOWN"}}
    ]
    result = await communications.updates(SINCE)
    assert [item.kind for item in result.items] == ["notification"]
    assert "100" in str(result.warnings) and "Chatvarsler" in str(result.warnings)
    assert "private" not in result.model_dump_json()


async def test_only_verified_group_chats_can_be_listed_cached_or_read(
    communications: Communications, client: AsyncMock
) -> None:
    blocked = [
        {**CHAT, "id": "DM", "type": "DM", "participants": ["a", "b", "c"]},
        {**CHAT, "id": "TWO", "participants": ["a", "b"]},
        {**CHAT, "id": "UNKNOWN", "type": "UNKNOWN"},
        {**CHAT, "id": "FOREIGN", "groupId": "FOREIGN"},
        {**CHAT, "id": "MISSING", "groupId": None},
        {**CHAT, "id": "AMBIGUOUS"},
        {**CHAT, "id": "AMBIGUOUS", "type": "DM"},
        {**CHAT, "id": "../DM"},
    ]
    client.get_chats.return_value = [{**item, "name": "private chat"} for item in blocked] + [
        {**CHAT, "participants": ["private_a", "private_b", "private_c"], "unread": True},
        {
            "id": "CLUB",
            "type": "CLUB_MESSAGE",
            "groupId": "SECOND",
            "message": {"text": "private preview", "timestamp": SINCE.isoformat()},
        },
    ]
    index = await communications.chats()
    assert [item.id for item in index.items] == ["TEAM_CHAT", "CLUB"]
    assert "gruppe-ID" in str(index.warnings)
    assert index.items[0].unread is True and index.items[1].timestamp == SINCE
    cached = communications.cache.get("chats", FeedResult)
    assert cached == index and "private" not in index.model_dump_json()
    assert [item.id for item in (await communications.chats("team-b")).items] == ["CLUB"]
    for key in [str(item["id"]) for item in blocked] + ["UNLISTED"]:
        with pytest.raises(NotFoundError):
            await communications.messages(key)
    client.get_chats.assert_awaited_once_with(limit=20)
    client.get_chat_messages.assert_not_awaited()


async def test_messages_keep_chronology_and_reject_inconsistent_rows(
    communications: Communications, client: AsyncMock
) -> None:
    client.get_chats.return_value = [CHAT]
    message = {"chatId": "TEAM_CHAT", "text": "private", "timestamp": NOW, "user": "private"}
    client.get_chat_messages.return_value = [
        {**message, "msgNum": 4, "text": "Siste"},
        {**message, "msgNum": 3, "text": "Ny"},
        {**message, "msgNum": 2, "text": "Start", "timestamp": SINCE.isoformat()},
        {**message, "msgNum": 1, "timestamp": OLD},
        {**message, "chatId": "DM"},
        {**message, "groupId": "SECOND"},
        {**message, "type": "DM"},
        {**message, "chatType": "DM"},
        {**message, "timestamp": "malformed"},
    ]
    result = await communications.messages("TEAM_CHAT", SINCE)
    client.get_chat_messages.assert_awaited_once_with(chat_id="TEAM_CHAT", limit=10)
    assert [item.text for item in result.items] == ["Start", "Ny", "Siste"]
    assert [item.id for item in result.items] == ["TEAM_CHAT:2", "TEAM_CHAT:3", "TEAM_CHAT:4"]
    assert len(result.warnings) == 2
    assert "private" not in result.model_dump_json()


async def test_recent_chats_bound_requests_preserve_partial_results_and_warn(
    communications: Communications, client: AsyncMock
) -> None:
    client.get_chats.return_value = [
        {**CHAT, "id": "OLD", "newestTimestamp": OLD},
        *[{**CHAT, "id": f"C{i}"} for i in range(19)],
    ]
    client.get_chat_messages.side_effect = [
        RuntimeError("private text"),
        [{"msgNum": i + 1, "timestamp": NOW, "text": f"Item {i}"} for i in range(10)],
        [{"msgNum": 1, "timestamp": SINCE.isoformat(), "text": "Start"}],
        [],
        [],
    ]
    result = await communications.recent_messages(SINCE)
    assert client.get_chat_messages.await_args_list == [
        call(chat_id=f"C{i}", limit=10) for i in range(5)
    ]
    assert len(result.items) == 11 and result.items[-1].text == "Start"
    assert all(value in str(result.warnings) for value in ("20", "10", "5", "Kunne ikke"))
    assert "private" not in result.model_dump_json()


async def test_recent_chats_use_preview_time_and_skip_old_or_unselected_teams(
    communications: Communications, client: AsyncMock
) -> None:
    client.get_chats.return_value = [
        {**CHAT, "id": "OLD", "newestTimestamp": None, "message": {"timestamp": OLD}},
        {**CHAT, "id": "OTHER", "groupId": "SECOND"},
        {**CHAT, "newestTimestamp": None, "message": {"timestamp": SINCE.isoformat()}},
    ]
    client.get_chat_messages.return_value = [{"msgNum": 9, "timestamp": NOW, "text": "Siste"}]
    result = await communications.recent_messages(SINCE, "team-a")
    client.get_chat_messages.assert_awaited_once_with(chat_id="TEAM_CHAT", limit=10)
    assert result.items[0].text == "Siste" and "Eldre meldinger" in str(result.warnings)


async def test_rate_limit_stops_more_requests_but_authentication_failure_propagates(
    communications: Communications, client: AsyncMock
) -> None:
    client.get_chats.return_value = [CHAT, {**CHAT, "id": "SECOND_CHAT"}]
    client.get_chat_messages.return_value = {"status": 429}
    result = await communications.recent_messages(SINCE)
    client.get_chat_messages.assert_awaited_once()
    assert not result.items and "begrenset" in str(result.warnings)
    client.get_chat_messages.return_value = {"status": 401}
    with pytest.raises(AuthenticationError):
        await communications.recent_messages(SINCE)


async def test_missing_configuration_and_malformed_responses(
    communications: Communications, client: AsyncMock
) -> None:
    empty = Communications(communications.api, TTLCache(), FamilyConfig())
    assert not (await empty.chats()).items
    assert not (await empty.updates(SINCE)).items
    with pytest.raises(ConfigurationError):
        await communications.updates(SINCE, "invalid")
    client.get_chats.assert_not_awaited()
    client.get_activities.assert_not_awaited()
    client.get_activities.return_value = {"error": "private"}
    with pytest.raises(UpstreamError, match="Ugyldig"):
        await communications.updates(SINCE)
