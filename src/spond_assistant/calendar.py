"""Portable iCalendar snapshots and optional read-only macOS busy intervals."""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from pydantic import TypeAdapter

from .errors import ConfigurationError
from .models import BusyPeriod, FamilyEvent, OutputModel
from .windows import Window


class CalendarExport(OutputModel):
    count: int
    skipped_without_end: int
    ics: str


def _text(value: str) -> str:
    clean = " ".join(value.split())
    return clean.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;")


def _stamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _fold(line: str) -> str:
    result: list[str] = []
    part = ""
    for char in line:
        if len((part + char).encode("utf-8")) > 75:
            result.append(part)
            part = " "
        part += char
    result.append(part)
    return "\r\n".join(result)


def calendar_export(events: list[FamilyEvent], now: datetime, tentative: bool) -> CalendarExport:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Spond Assistant//Family//NO",
        "CALSCALE:GREGORIAN",
    ]
    count = skipped = 0
    for event in events:
        statuses = {p.status for p in event.people}
        accepted = "accepted" in statuses
        if event.cancelled or not (accepted or (tentative and "unanswered" in statuses)):
            continue
        if not event.start or not event.end or event.end <= event.start:
            skipped += 1
            continue
        uid = uuid5(NAMESPACE_URL, "spond-assistant/event/" + event.id)
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}@spond-assistant.local",
                f"DTSTAMP:{_stamp(now)}",
                f"DTSTART:{_stamp(event.start)}",
                f"DTEND:{_stamp(event.end)}",
                "CLASS:PRIVATE",
                "STATUS:CONFIRMED" if accepted else "STATUS:TENTATIVE",
                "SUMMARY:" + _text(event.heading),
            ]
        )
        if event.location:
            lines.append("LOCATION:" + _text(event.location))
        if event.meeting_time:
            lines.append("DESCRIPTION:Oppmøte " + event.model_dump(mode="json")["meeting_time"])
        lines.append("END:VEVENT")
        count += 1
    lines.append("END:VCALENDAR")
    return CalendarExport(
        count=count,
        skipped_without_end=skipped,
        ics="".join(_fold(line) + "\r\n" for line in lines),
    )


def calendar_helper() -> Path:
    override = os.environ.get("SPOND_CALENDAR_HELPER", "").strip()
    return Path(override).expanduser() if override else Path(sys.prefix) / "bin" / "spond-calendar"


async def apple_busy(window: Window) -> list[BusyPeriod]:
    """CLI only. Never trigger a permission request from a scheduled command."""
    try:
        proc = await asyncio.create_subprocess_exec(
            str(calendar_helper()),
            "busy",
            str(int(window.start.timestamp())),
            str(int(window.stop.timestamp()) + 1),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home())},
        )
        try:
            output, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode != 0:
            raise ConfigurationError(
                "Apple Kalender er utilgjengelig. Kontroller kalendertilgangen."
            )
        return TypeAdapter(list[BusyPeriod]).validate_json(output)
    except (OSError, ValueError, TimeoutError) as exc:
        raise ConfigurationError(
            "Kunne ikke lese Apple Kalender. Kontroller kalenderhjelperen."
        ) from exc
