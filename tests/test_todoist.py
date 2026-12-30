import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from typer.testing import CliRunner

from conftest import GROUP_ID, MEMBER_ID
from spond_assistant import cli, todoist
from spond_assistant.errors import (
    ConfigurationError,
    ConfirmationRequiredError,
    NotFoundError,
    ReadOnlyError,
    UnconfirmedWriteError,
)

NOW = datetime(2027, 1, 5, 8, tzinfo=UTC)


@pytest.fixture
def suggestions(writable_service, client, raw_event):
    writable_service.todoist_token = "fake-token"
    writable_service.todoist_project = "target"
    writable_service.clock = lambda: NOW
    raw_event.update(
        startTimestamp=(NOW + timedelta(days=1)).isoformat(),
        endTimestamp=(NOW + timedelta(days=1, hours=1)).isoformat(),
        rsvpDate=(NOW + timedelta(hours=1)).isoformat(),
    )
    client.get_events.return_value = [
        raw_event,
        {**raw_event, "id": "expired", "rsvpDate": NOW.isoformat()},
        {**raw_event, "id": "off", "cancelled": True},
    ]
    client.wall_pages["PLAIN"] = [
        {
            "id": "post",
            "groupId": GROUP_ID,
            "timestamp": NOW.isoformat(),
            "body": "Dugnad på søndag. Privat melding.",
        },
        {"id": "hello", "groupId": GROUP_ID, "timestamp": NOW.isoformat(), "body": "God helg!"},
        {
            "id": "old",
            "groupId": GROUP_ID,
            "timestamp": (NOW - timedelta(days=8)).isoformat(),
            "body": "Husk dugnad",
        },
    ]
    return writable_service


async def test_suggestions_separate_drafts_without_writes(suggestions, monkeypatch):
    create = AsyncMock()
    monkeypatch.setattr(todoist, "create", create)
    rsvp, post = await suggestions.todoist_suggestions()
    assert rsvp.source == "rsvp" and rsvp.due == NOW + timedelta(hours=1)
    assert post.source == "post" and post.due is None
    assert "Privat melding" in post.preview and "Privat" not in post.content
    assert (await suggestions.todoist_suggestions())[1].key == post.key
    create.assert_not_called()


async def test_no_writes_without_both_guards(service, writable_service, client):
    with pytest.raises(ReadOnlyError):
        await service.todoist_create("x", confirm=True)
    with pytest.raises(ConfirmationRequiredError):
        await writable_service.todoist_create("x", confirm=False)
    with pytest.raises(ConfigurationError):
        await writable_service.todoist_create("x", confirm=True)
    client.get_events.assert_not_called()


@pytest.mark.parametrize("kind", ["answered", "expired", "edited", "project"])
async def test_reject_stale_confirmations(suggestions, client, kind, monkeypatch):
    create = AsyncMock()
    monkeypatch.setattr(todoist, "create", create)
    rsvp, post = await suggestions.todoist_suggestions()
    if kind == "answered":
        client.get_events.return_value[0]["responses"] = {"acceptedIds": [MEMBER_ID]}
    if kind == "expired":
        suggestions.clock = lambda: NOW + timedelta(hours=1)
    if kind == "edited":
        client.wall_pages["PLAIN"][0]["body"] = "Dugnad på mandag."
    if kind == "project":
        suggestions.todoist_project = "elsewhere"
    with pytest.raises(NotFoundError):
        await suggestions.todoist_create(post.key if kind == "edited" else rsvp.key, confirm=True)
    create.assert_not_called()


async def test_sync_receipt_and_stable_command_uuid(suggestions, monkeypatch):
    commands = []

    async def post(self, url, headers, data):
        assert url == "https://api.todoist.com/api/v1/sync"
        assert headers == {"Authorization": "Bearer fake-token"}
        assert "Privat" not in data["commands"] and MEMBER_ID not in data["commands"]
        (command,) = json.loads(data["commands"])
        commands.append(command)
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "sync_status": {command["uuid"]: "ok"},
                "temp_id_mapping": {command["temp_id"]: "task-id"},
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    rsvp, post_item = await suggestions.todoist_suggestions()
    for item in [rsvp, rsvp, post_item]:
        receipt = await suggestions.todoist_create(item.key, confirm=True)
        assert receipt.task_id == "task-id"
    assert commands[0] == commands[1]
    assert commands[0]["type"] == "item_add"
    assert commands[0]["args"] == {
        "project_id": "target",
        "content": rsvp.content,
        "due": {"date": "2027-01-05T09:00:00Z", "timezone": "Europe/Oslo"},
    }
    assert commands[2]["args"] == {"content": post_item.content, "project_id": "target"}


@pytest.mark.parametrize("status", [200, 403, 429, 503, None])
async def test_sync_ambiguous_outcome_not_retried(status, monkeypatch, suggestions):
    post = AsyncMock()
    if status is None:
        post.side_effect = httpx.ReadTimeout("private timeout")
    else:
        post.return_value = httpx.Response(
            status,
            request=httpx.Request("POST", "https://example.invalid"),
            json={"sync_status": {}, "error": "private error"},
        )
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    key = (await suggestions.todoist_suggestions())[0].key
    with pytest.raises(ConfigurationError if status == 403 else UnconfirmedWriteError) as failure:
        await suggestions.todoist_create(key, confirm=True)
    assert "private" not in str(failure.value)
    post.assert_awaited_once()


def test_cli_only_creates_selected_suggestion(suggestions, monkeypatch):
    runner = CliRunner()
    monkeypatch.setattr(cli, "_with_service", lambda action: action(suggestions))
    create = AsyncMock(return_value=todoist.TaskReceipt(task_id="task"))
    monkeypatch.setattr(todoist, "create", create)
    preview = runner.invoke(cli.app, ["todoist"])
    assert preview.exit_code == 0
    key = json.loads(preview.stdout)[0]["key"]
    assert runner.invoke(cli.app, ["todoist", "--confirm"]).exit_code != 0
    assert runner.invoke(cli.app, ["todoist", "--create", key]).exit_code != 0
    create.assert_not_called()
    result = runner.invoke(cli.app, ["todoist", "--create", key, "--confirm"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["task_id"] == "task"
    create.assert_awaited_once()
