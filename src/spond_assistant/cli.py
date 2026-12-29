"""Typer command-line interface backed exclusively by SpondService."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, TypeVar

import typer
from pydantic import BaseModel, TypeAdapter

from .briefing import render_morning
from .config import load_settings
from .errors import SpondAssistantError
from .factory import create_service
from .logging import configure_logging
from .models import BusyPeriod
from .service import SpondService
from .setup import config_path, diagnose, setup

app = typer.Typer(
    name="spond",
    help="Privacy-conscious personal Spond CLI and MCP server.",
    no_args_is_help=True,
)
mcp_app = typer.Typer(help="Run Model Context Protocol transports.", no_args_is_help=True)
app.add_typer(mcp_app, name="mcp")
T = TypeVar("T")


def _json_default(value: object) -> str:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


def _print_result(value: BaseModel | Sequence[BaseModel]) -> None:
    payload: dict[str, object] | list[dict[str, object]]
    if isinstance(value, BaseModel):
        payload = value.model_dump(mode="json")
    else:
        payload = [item.model_dump(mode="json") for item in value]
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default))


async def _with_service(action: Callable[[SpondService], Awaitable[T]]) -> T:
    settings = load_settings()
    configure_logging(settings.log_level)
    service = create_service(settings)
    try:
        return await action(service)
    finally:
        await service.close()


def _execute(
    action: Callable[[SpondService], Awaitable[T]],
    display: Callable[[T], None],
) -> None:
    try:
        display(asyncio.run(_with_service(action)))
    except SpondAssistantError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None


def _run(action: Callable[[SpondService], Awaitable[BaseModel | Sequence[BaseModel]]]) -> None:
    _execute(action, _print_result)


@app.command("setup")
def setup_command(
    output: Annotated[Path | None, typer.Option("--output", help="New family YAML path.")] = None,
) -> None:
    """Select groups and people by number locally, without copying IDs."""
    try:
        asyncio.run(setup(output or config_path()))
    except SpondAssistantError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from None


@app.command("doctor")
def doctor(online: Annotated[bool, typer.Option("--online")] = False) -> None:
    """Check configuration offline or verify group and member mappings with Spond."""
    report = asyncio.run(diagnose(online))
    _print_result(report)
    if report.issues:
        raise typer.Exit(1)


Days = Annotated[int, typer.Option("--days", min=1, max=365)]
BusyFile = Annotated[
    Path | None, typer.Option("--busy-file", help="JSON list of calendar intervals.")
]


def _busy(path: Path | None) -> list[BusyPeriod]:
    if path is None:
        return []
    try:
        return TypeAdapter(list[BusyPeriod]).validate_json(path.read_bytes())
    except (OSError, ValueError):
        raise typer.BadParameter(
            "Use a JSON list of start/end timestamps with time zones.", param_hint="--busy-file"
        ) from None


@app.command("family")
def family(days: Days = 7) -> None:
    """Show a single chronological schedule with each person's response."""
    _run(lambda service: service.family_events(days))


@app.command("deadlines")
def deadlines(
    days: Days = 30,
    person: Annotated[str | None, typer.Option("--person")] = None,
) -> None:
    """List unanswered invitations by deadline, with expired ones separate."""
    _run(lambda service: service.deadlines(days, person))


@app.command("conflicts")
def conflicts(days: Days = 7, busy_file: BusyFile = None) -> None:
    """Check for overlapping activities and optional calendar intervals."""
    busy = _busy(busy_file)
    _run(lambda service: service.conflicts(days, busy))


@app.command("changes")
def changes() -> None:
    """Compare events and recent posts against the last successful check."""
    _run(lambda service: service.changes())


@app.command("morning")
def morning(
    busy_file: BusyFile = None,
    text: Annotated[bool, typer.Option("--text", help="Show a short Norwegian briefing.")] = False,
) -> None:
    """Return today's family agenda, conflicts, deadlines and changes in Oslo time."""
    busy = _busy(busy_file)
    if text:
        _execute(
            lambda service: service.morning(busy), lambda report: typer.echo(render_morning(report))
        )
    else:
        _run(lambda service: service.morning(busy))


@app.command("groups")
def groups() -> None:
    """List available groups with stable IDs."""
    _run(lambda service: service.groups())


@app.command("events")
def events(
    person: Annotated[str, typer.Option("--person", help="Configured person alias.")],
    days: Annotated[int, typer.Option("--days", min=1, max=365)] = 7,
) -> None:
    """List upcoming events for a configured person."""
    _run(lambda service: service.events(person, days))


@app.command("unanswered")
def unanswered(
    person: Annotated[str, typer.Option("--person", help="Configured person alias.")],
    days: Annotated[int, typer.Option("--days", min=1, max=365)] = 14,
) -> None:
    """List events awaiting a person's response."""
    _run(lambda service: service.unanswered(person, days))


@app.command("event")
def event(event_id: Annotated[str, typer.Argument(help="Stable Spond event ID.")]) -> None:
    """Show one event by stable ID."""
    _run(lambda service: service.event(event_id))


@app.command("search")
def search(
    query: Annotated[str, typer.Argument(help="Case-insensitive event text query.")],
    days: Annotated[int, typer.Option("--days", min=1, max=365)] = 30,
) -> None:
    """Search event headings and descriptions."""
    _run(lambda service: service.search(query, days))


@app.command("posts")
def posts(
    group: Annotated[str, typer.Option("--group", help="Configured group alias or ID.")],
    since: Annotated[str, typer.Option("--since", help="Duration, e.g. 2h, 7d, P7D.")] = "7d",
) -> None:
    """List recent group-wall posts."""
    try:
        duration = parse_duration(since)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--since") from None
    _run(lambda service: service.posts(group, duration))


@app.command("respond")
def respond(
    event_id: Annotated[str, typer.Argument(help="Stable Spond event ID.")],
    person: Annotated[str, typer.Option("--person", help="Configured person alias.")],
    accept: Annotated[bool, typer.Option("--accept", help="Accept the event.")] = False,
    decline: Annotated[bool, typer.Option("--decline", help="Decline the event.")] = False,
    confirm: Annotated[
        bool, typer.Option("--confirm", help="Explicitly confirm this write.")
    ] = False,
) -> None:
    """Accept or decline an event (write; read-only by default)."""
    if accept == decline:
        raise typer.BadParameter("Choose exactly one of --accept or --decline.")
    _run(lambda service: service.respond(event_id, person, accept=accept, confirm=confirm))


@app.command("message")
def message(
    recipient: Annotated[str, typer.Option("--recipient", help="Configured recipient alias.")],
    text: Annotated[str, typer.Option("--text", help="Message body (never logged).")],
    confirm: Annotated[
        bool, typer.Option("--confirm", help="Explicitly confirm this write.")
    ] = False,
) -> None:
    """Send a direct Spond message (write; read-only by default)."""
    _run(lambda service: service.message(recipient, text, confirm=confirm))


@mcp_app.command("stdio")
def mcp_stdio() -> None:
    """Run MCP over stdio."""
    from .mcp_server import run_stdio

    run_stdio()


@mcp_app.command("http")
def mcp_http(
    host: Annotated[str | None, typer.Option(help="Bind host (default from environment).")] = None,
    port: Annotated[int | None, typer.Option(help="Bind port (default from environment).")] = None,
) -> None:
    """Run MCP over streamable HTTP."""
    from .mcp_server import run_http

    run_http(host=host, port=port)


def parse_duration(value: str) -> timedelta:
    compact = re.fullmatch(r"(?i)(\d+(?:\.\d+)?)([mhdw])", value.strip())
    if compact:
        amount = float(compact.group(1))
        factors = {"m": 60, "h": 3600, "d": 86400, "w": 604800}
        return timedelta(seconds=amount * factors[compact.group(2).lower()])
    iso_days = re.fullmatch(r"(?i)P(\d+)D", value.strip())
    if iso_days:
        return timedelta(days=int(iso_days.group(1)))
    raise ValueError("Use a positive duration such as 30m, 2h, 7d, 2w, or P7D.")


if __name__ == "__main__":
    app()
