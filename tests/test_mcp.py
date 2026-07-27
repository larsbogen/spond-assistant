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
    } == names


@pytest.mark.asyncio
async def test_mcp_write_schemas_have_confirmation() -> None:
    tools = {tool.name: tool for tool in await mcp_server.mcp.list_tools()}
    for name in ("respond", "message", "respond_to_event"):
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
