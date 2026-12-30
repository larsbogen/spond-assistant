from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from spond_assistant import mcp_server
from spond_assistant.errors import ReadOnlyError
from spond_assistant.mcp_server import MessageInput, RespondInput


@pytest.mark.asyncio
async def test_mcp_exposes_equivalent_and_compatibility_tools() -> None:
    tools = await mcp_server.mcp.list_tools()
    names = {tool.name for tool in tools}
    assert {
        "groups",
        "family",
        "deadlines",
        "conflicts",
        "changes",
        "morning",
        "coach",
        "transport",
        "calendar",
        "todoist_suggestions",
        "todoist_create",
        "events",
        "unanswered",
        "event",
        "search",
        "posts",
        "respond",
        "message",
        "list_groups",
        "get_upcoming_events",
        "get_event_details",
        "get_attendance",
        "respond_to_event",
        "search_events",
        "get_posts",
        "polls",
        "get_family_digest",
        "get_updates",
        "get_post_comments",
        "get_chats",
        "get_chat_messages",
        "get_attachment",
    } == names


@pytest.mark.asyncio
async def test_mcp_write_schemas_have_confirmation() -> None:
    tools = {tool.name: tool for tool in await mcp_server.mcp.list_tools()}
    for name in ("respond", "message", "respond_to_event", "todoist_create"):
        rendered = str(tools[name].inputSchema)
        assert "confirm" in rendered


def test_typed_respond_requires_exactly_one_action() -> None:
    with pytest.raises(ValidationError):
        RespondInput(event_id="event", person="person")
    with pytest.raises(ValidationError):
        RespondInput(event_id="event", person="person", accept=True, decline=True)


@pytest.mark.asyncio
async def test_mcp_message_passes_explicit_confirmation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = AsyncMock()
    service.message.side_effect = ReadOnlyError("blocked")
    monkeypatch.setattr(mcp_server, "_service", service)
    with pytest.raises(Exception, match="blocked"):
        await mcp_server.message_tool(
            MessageInput(recipient="recipient", text="private", confirm=True)
        )
    service.message.assert_awaited_once_with("recipient", "private", confirm=True)


def test_http_non_loopback_requires_auth(monkeypatch: pytest.MonkeyPatch, family) -> None:
    settings = mcp_server.Settings(
        username="u",
        password="p",
        family=family,
        host="0.0.0.0",
        mcp_auth_token="",
    )
    monkeypatch.setattr(mcp_server, "load_settings", lambda: settings)
    with pytest.raises(SystemExit, match="MCP_AUTH_TOKEN"):
        mcp_server.run_http()


@pytest.mark.parametrize("name", ["family", "deadlines", "conflicts", "changes", "morning"])
async def test_mcp_overview_tools_support_empty_arguments(monkeypatch, service, tmp_path, name):
    service.history.directory = tmp_path
    monkeypatch.setattr(mcp_server, "_service", service)
    _, result = await mcp_server.mcp.call_tool(name, {})
    if name == "changes":
        assert result["status"] == "baseline"
    elif name == "morning":
        assert result["changes"]["status"] == "baseline"
    else:
        assert result["count"] == (0 if name == "conflicts" else 1)


async def test_calendar_overlap_over_mcp(monkeypatch, service, raw_event):
    monkeypatch.setattr(mcp_server, "_service", service)
    _, result = await mcp_server.mcp.call_tool(
        "conflicts",
        {
            "input": {
                "busy": [
                    {
                        "start": raw_event["startTimestamp"],
                        "end": raw_event["endTimestamp"],
                    }
                ]
            }
        },
    )
    assert result["count"] == 1 and result["items"][0]["tentative"]


@pytest.mark.parametrize("confirm", ["yes", 1, "true"])
def test_mcp_requires_a_boolean_confirmation(confirm):
    with pytest.raises(ValidationError):
        MessageInput(recipient="coach", text="test", confirm=confirm)


async def test_family_morning_over_mcp_session(monkeypatch, service, client, tmp_path):
    from mcp.shared.memory import create_connected_server_and_client_session

    settings = mcp_server.Settings(username="test", password="test", family=service.family)
    monkeypatch.setattr(mcp_server, "load_settings", lambda: settings)
    monkeypatch.setattr(mcp_server, "configure_logging", lambda _: None)
    monkeypatch.setattr(mcp_server, "create_service", lambda _: service)
    service.history.directory = tmp_path
    async with create_connected_server_and_client_session(mcp_server.mcp) as session:
        for name in ("family", "deadlines", "conflicts", "changes", "morning"):
            response = await session.call_tool(name, {})
            assert not response.isError and response.structuredContent is not None
        assert response.structuredContent["changes"]["status"] == "baseline"
        later = await session.call_tool("morning", {})
        assert later.structuredContent["changes"]["status"] == "compared"
    client.clientsession.close.assert_awaited_once()
    client.send_message.assert_not_called()
    client.change_response.assert_not_called()


async def test_phase_three_via_mcp(monkeypatch, service):
    monkeypatch.setattr(mcp_server, "_service", service)
    for command, arguments in [
        ("coach", {"group": "team-a"}),
        ("calendar", {"tentative": True}),
        ("transport", {"minutes": 30, "buffer": 10}),
        ("todoist_suggestions", None),
    ]:
        _, result = await mcp_server.mcp.call_tool(
            command, {"input": arguments} if arguments else {}
        )
        assert result["count"] == 1
        if command == "coach":
            assert result["items"][0]["names"] is None
        if command == "transport":
            assert result["items"][0]["departure"] is not None
        if command == "calendar":
            assert "BEGIN:VCALENDAR" in result["ics"]
    with pytest.raises(Exception, match="read-only"):
        await mcp_server.mcp.call_tool(
            "todoist_create", {"input": {"key": "anything", "confirm": True}}
        )
