"""Compact Norwegian terminal output. Keep JSON as the automation interface."""

from datetime import datetime

from .models import MorningReport
from .windows import OSLO

_STATUS = {
    "accepted": "påmeldt",
    "declined": "avmeldt",
    "waiting": "venteliste",
    "unanswered": "ubesvart",
    "unknown": "ukjent svarstatus",
}
_KINDS = {
    "new": "Ny aktivitet",
    "changed": "Endret",
    "cancelled": "Avlyst",
    "reinstated": "Gjenåpnet",
    "new_post": "Nytt innlegg",
    "updated_post": "Endret innlegg",
}
_FIELDS = {
    "heading": "tittel",
    "start": "starttid",
    "end": "sluttid",
    "location": "sted",
    "meeting_time": "oppmøtetid",
    "description": "beskrivelse",
    "response_deadline": "svarfrist",
}


def _time(value: datetime, *, date: bool = False) -> str:
    return value.astimezone(OSLO).strftime("%d.%m. kl. %H.%M" if date else "%H.%M")


def render_morning(report: MorningReport) -> str:
    lines = [f"Spond · {report.day:%d.%m.%Y}", "", "I dag"]
    if not report.today:
        lines.append("Ingen flere aktiviteter i dag.")
    for event in report.today:
        if event.start is None:
            continue
        parts = [
            _time(event.start) + (f"\N{EN DASH}{_time(event.end)}" if event.end else ""),
            event.heading,
        ]
        if event.cancelled:
            parts.insert(0, "AVLYST")
        else:
            if event.meeting_time:
                parts.append(f"Oppmøte {_time(event.meeting_time)}")
            if event.location:
                parts.append(event.location)
            parts.extend(f"{p.person} {_STATUS[p.status]}" for p in event.people)
        lines.append(" · ".join(parts))
        if event.description and not event.cancelled:
            lines.append("  " + " ".join(event.description.split())[:240])
    if report.deadlines:
        lines.extend(["", "Svarfrister"])
        for item in report.deadlines:
            due = "Ingen oppgitt frist"
            if item.deadline:
                action = "Utløpt" if item.status == "expired" else "Svar innen"
                due = f"{action} {_time(item.deadline, date=True)}"
            lines.append(f"{due} · {item.person} · {item.heading}")
    if report.conflicts:
        lines.extend(["", "Kollisjoner"])
        for clash in report.conflicts:
            label = "Mulig overlapp" if clash.tentative else "Overlapp"
            lines.append(
                f"{label} {_time(clash.start)}\N{EN DASH}{_time(clash.end)} · "
                f"{clash.first.heading} og {clash.second.heading}"
            )
    lines.extend(["", "Endringer siden sist"])
    if report.changes.status == "baseline":
        lines.append("Nytt grunnlag lagret. Endringer vises ved neste vellykkede sjekk.")
    elif report.changes.status == "compared" and not report.changes.items:
        lines.append("Ingen endringer registrert.")
    for change in report.changes.items:
        parts = [_KINDS[change.kind], change.heading]
        if change.group_name:
            parts.append(change.group_name)
        if change.start:
            when = _time(change.start, date=True)
            if change.previous_start:
                when = f"{_time(change.previous_start, date=True)} → {when}"
            parts.append(when)
        if change.fields:
            parts.append(", ".join(_FIELDS.get(field, field) for field in change.fields))
        lines.append(" · ".join(parts))
    lines.extend([*report.changes.warnings, *report.warnings])
    return "\n".join("".join(c for c in line if c.isprintable()) for line in lines)
