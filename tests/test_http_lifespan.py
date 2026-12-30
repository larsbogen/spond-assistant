"""Exercise the stateless MCP HTTP app in memory, including application shutdown."""

import asyncio
from unittest.mock import Mock

import httpx

from spond_assistant import mcp_server


async def test_stateless_requests_share_one_spond_session(monkeypatch, service, client):
    settings = mcp_server.Settings(
        username="test", password="test", family=service.family, mcp_auth_token="test"
    )
    factory = Mock(return_value=service)
    run = Mock()
    monkeypatch.setattr(mcp_server, "load_settings", lambda: settings)
    monkeypatch.setattr(mcp_server, "configure_logging", lambda _: None)
    monkeypatch.setattr(mcp_server, "create_service", factory)
    monkeypatch.setattr(mcp_server.uvicorn, "run", run)
    monkeypatch.setattr(mcp_server, "_service", None)
    # FastMCP lazily creates a single-use manager. Keep it local to this test.
    monkeypatch.setattr(mcp_server.mcp, "_session_manager", None)
    mcp_server.run_http()
    app = run.call_args.args[0]

    async with (
        asyncio.timeout(5),
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8080",
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": "Bearer test",
            },
        ) as http,
    ):
        factory.assert_called_once_with(settings)

        async def groups(request_id):
            response = await http.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": "tools/call",
                    "params": {"name": "groups", "arguments": {}},
                },
            )
            assert response.status_code == 200
            data = response.json()
            assert data["id"] == request_id
            assert data["result"]["structuredContent"]["count"] == 1

        await asyncio.gather(groups(1), groups(2))
        await groups(3)
        assert mcp_server._service is service
        client.get_groups.assert_awaited_once()
        client.clientsession.close.assert_not_awaited()

    factory.assert_called_once_with(settings)
    client.clientsession.close.assert_awaited_once()
    assert mcp_server._service is None
