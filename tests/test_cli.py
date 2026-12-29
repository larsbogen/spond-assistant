from __future__ import annotations

from datetime import timedelta

import pytest
from typer.testing import CliRunner

from spond_assistant.cli import app, parse_duration

runner = CliRunner()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("30m", timedelta(minutes=30)),
        ("2h", timedelta(hours=2)),
        ("7d", timedelta(days=7)),
        ("2w", timedelta(weeks=2)),
        ("P7D", timedelta(days=7)),
    ],
)
def test_parse_duration(raw: str, expected: timedelta) -> None:
    assert parse_duration(raw) == expected


def test_invalid_duration() -> None:
    with pytest.raises(ValueError):
        parse_duration("yesterday")


def test_root_help_lists_requested_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in (
        "groups",
        "events",
        "unanswered",
        "event",
        "search",
        "posts",
        "respond",
        "message",
        "mcp",
    ):
        assert command in result.stdout


@pytest.mark.parametrize(
    "args",
    [
        ["groups", "--help"],
        ["events", "--help"],
        ["unanswered", "--help"],
        ["event", "--help"],
        ["search", "--help"],
        ["posts", "--help"],
        ["respond", "--help"],
        ["message", "--help"],
        ["mcp", "--help"],
        ["mcp", "stdio", "--help"],
        ["mcp", "http", "--help"],
    ],
)
def test_all_help_outputs(args: list[str]) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.stdout


def test_respond_requires_exactly_one_action() -> None:
    result = runner.invoke(
        app,
        ["respond", "event-id", "--person", "child-a", "--confirm"],
    )
    assert result.exit_code != 0
    assert "exactly one" in result.output


@pytest.mark.parametrize("command", ["family", "deadlines", "conflicts", "changes", "morning"])
def test_overview_cli_json(command, service, monkeypatch, tmp_path):
    import json

    from spond_assistant import cli

    monkeypatch.setattr(cli, "load_settings", lambda: type("Settings", (), {"log_level": "INFO"}))
    monkeypatch.setattr(cli, "configure_logging", lambda level: None)
    monkeypatch.setattr(cli, "create_service", lambda settings: service)
    service.history.directory = tmp_path
    result = runner.invoke(app, [command])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    if command == "morning":
        assert data["changes"]["status"] == "baseline"
    elif command == "changes":
        assert data["status"] == "baseline"
    elif command == "conflicts":
        assert not data
    else:
        assert len(data) == 1


def test_busy_input_rejects_naive_times_and_hides_values(tmp_path):
    path = tmp_path / "busy.json"
    path.write_text('[{"heading":"private","start":"2026-03-04T01:00","end":"2026-03-04T02:00"}]')
    result = runner.invoke(app, ["conflicts", "--busy-file", str(path)])
    assert result.exit_code == 2
    assert "private" not in result.output


def test_cli_norwegian_briefing_with_calendar(tmp_path, monkeypatch, service, client):
    import json
    from datetime import UTC, datetime

    from spond_assistant import cli

    monkeypatch.setattr(cli, "configure_logging", lambda _: None)
    monkeypatch.setattr(cli, "load_settings", lambda: type("Settings", (), {"log_level": "INFO"}))
    monkeypatch.setattr(cli, "create_service", lambda _: service)
    service.history.directory = tmp_path
    service.clock = lambda: datetime(2026, 12, 29, 7, tzinfo=UTC)
    event = client.get_events.return_value[0]
    event.update(
        startTimestamp="2026-12-29T16:00:00Z",
        endTimestamp="2026-12-29T17:00:00Z",
        rsvpDate="2026-12-29T12:00:00Z",
    )
    busy = tmp_path / "busy.json"
    busy.write_text(json.dumps([{"start": "2026-12-29T16:00:00Z", "end": "2026-12-29T17:00:00Z"}]))
    result = runner.invoke(app, ["morning", "--busy-file", str(busy), "--text"])
    assert result.exit_code == 0, result.output
    assert "Mulig overlapp" in result.output and "Kalenderavtale" in result.output
    assert "17.00" in result.output and "Svar innen" in result.output
    assert "Kalenderavtale" not in (tmp_path / "morning.json").read_text()
