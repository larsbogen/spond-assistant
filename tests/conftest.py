"""Shared mocked Spond fixtures. Real network access is forbidden."""

from __future__ import annotations

import socket
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from spond_assistant.api import SafeSpondAPI
from spond_assistant.config import FamilyConfig
from spond_assistant.service import SpondService

GROUP_ID = "GROUP_STABLE_001"
MEMBER_ID = "MEMBER_STABLE_001"
RECIPIENT_ID = "MEMBER_STABLE_002"
EVENT_ID = "EVENT_STABLE_001"


@pytest.fixture(autouse=True)
def deny_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail every test that attempts real DNS or socket connections."""

    def blocked(*args: object, **kwargs: object) -> None:
        raise AssertionError("Tests must never access the real network")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


@pytest.fixture
def family() -> FamilyConfig:
    return FamilyConfig.model_validate(
        {
            "groups": {"team-a": {"id": GROUP_ID, "label": "Team A"}},
            "people": {"child-a": {"member_id": MEMBER_ID, "group_ids": [GROUP_ID]}},
            "recipients": {"coach-a": {"member_id": RECIPIENT_ID, "group_id": GROUP_ID}},
        }
    )


@pytest.fixture
def raw_event() -> dict[str, object]:
    now = datetime.now(UTC)
    return {
        "id": EVENT_ID,
        "heading": "Practice",
        "startTimestamp": (now + timedelta(days=1)).isoformat(),
        "endTimestamp": (now + timedelta(days=1, hours=1)).isoformat(),
        "rsvpDate": (now + timedelta(hours=6)).isoformat(),
        "description": "Bring equipment",
        "cancelled": False,
        "location": {
            "feature": "Sports field",
            "address": "Example road",
            "latitude": 59.9,
            "longitude": 10.7,
        },
        "responses": {
            "acceptedIds": [],
            "declinedIds": [],
            "unansweredIds": [MEMBER_ID],
        },
        "recipients": {"group": {"id": GROUP_ID}},
    }


@pytest.fixture
def client(raw_event: dict[str, object]) -> AsyncMock:
    mocked = AsyncMock()
    mocked.get_groups.return_value = [
        {
            "id": GROUP_ID,
            "name": "Team A",
            "members": [{"id": MEMBER_ID}, {"id": RECIPIENT_ID}],
        }
    ]
    mocked.get_events.return_value = [raw_event]
    mocked.get_event.return_value = raw_event
    mocked.get_chats.return_value = []
    mocked.get_chat_messages.return_value = []
    mocked.get_activities.return_value = []
    mocked.wall_pages = {
        "POLL": [],
        "PLAIN": [
            {
                "id": "POST_STABLE_001",
                "groupId": GROUP_ID,
                "timestamp": datetime.now(UTC).isoformat(),
                "body": "Private post content",
                "comments": [],
            }
        ],
    }
    mocked.get_wall_posts.side_effect = lambda *, kind, limit: mocked.wall_pages[kind][:limit]
    mocked.change_response.return_value = {
        "acceptedIds": [MEMBER_ID],
        "declinedIds": [],
    }
    mocked.send_message.return_value = {"id": "MESSAGE_STABLE_001"}
    mocked.clientsession = MagicMock()
    mocked.clientsession.closed = False
    mocked.clientsession.close = AsyncMock()
    return mocked


@pytest.fixture
def service(client: AsyncMock, family: FamilyConfig) -> SpondService:
    api = SafeSpondAPI(
        client,
        timeout=0.5,
        max_retries=2,
        requests_per_second=1_000_000,
    )
    return SpondService(api, family, read_only=True)


@pytest.fixture
def writable_service(client: AsyncMock, family: FamilyConfig) -> SpondService:
    api = SafeSpondAPI(
        client,
        timeout=0.5,
        max_retries=2,
        requests_per_second=1_000_000,
    )
    return SpondService(api, family, read_only=False)
