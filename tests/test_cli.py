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
