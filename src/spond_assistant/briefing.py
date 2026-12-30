"""Compact Norwegian terminal output. Keep JSON as the automation interface."""

from datetime import datetime

from .coaching import CoachReport
from .models import (
    AttachmentResult,
    Deadline,
    FamilyDigest,
    FamilyEvent,
    FeedItem,
    MorningReport,
    PostReport,
    Trip,
)
from .windows import OSLO

_STATUS = {
    "accepted": "påmeldt",
    "declined": "avmeldt",
    "waiting": "venteliste",
    "unanswered": "ubesvart",
    "unknown": "ukjent svarstatus",
}
_KINDS = {
    "response_reset": "Svar nullstilt",
    "new": "Ny aktivitet",
    "changed": "Endret",
    "cancelled": "Avlyst",
    "reinstated": "Gjenåpnet",
    "new_post": "Nytt innlegg",
    "updated_post": "Endret innlegg",
}
_FIELDS = {
    "heading": "tittel",
    "comments": "kommentarer",
    "attachments": "vedlegg",
    "options": "svaralternativer",
    "start": "starttid",
    "end": "sluttid",
    "location": "sted",
    "meeting_time": "oppmøtetid",
    "description": "beskrivelse",
    "response_deadline": "svarfrist",
}


def _time(value: datetime, *, date: bool = False) -> str:
    return value.astimezone(OSLO).strftime("%d.%m. kl. %H.%M" if date else "%H.%M")


def _preview(value: str, size: int = 240) -> str:
    text = " ".join(value.split())
    return text if len(text) <= size else text[: size - 1] + "…"


def _response_lines(digest: FamilyDigest) -> list[str]:
    rows = ["Svar trengs"]
    for item in digest.needs_response:
        parts: list[str] = []
        if item.reminded and item.kind != "reminder":
            parts.append("Purring")
        if item.deadline:
            parts.append(f"Svar innen {_time(item.deadline, date=True)}")
        if item.kind == "poll":
            parts.append("Avstemning")
        if item.person:
            parts.append(item.person)
        parts.append(_preview(item.heading))
        if item.group_name:
            parts.append(item.group_name)
        if item.start:
            parts.append(_time(item.start, date=True))
        if item.status == "unknown":
            parts.append("Sjekk svarstatus i Spond")
        rows.append(" · ".join(parts))
    if digest.warnings:
        rows.append("Oversikten kan være ufullstendig.")
        rows.extend(digest.warnings)
    elif not digest.needs_response:
        rows.append("Ingen svar venter.")
    return rows


def _news_lines(digest: FamilyDigest) -> list[str]:
    rows = [f"Nytt i Spond siden {_time(digest.since, date=True)}"]
    groups: dict[str, list[FeedItem]] = {}
    for item in digest.items:
        groups.setdefault(item.group_id, []).append(item)
    for items in groups.values():
        rows.append(items[0].group_name)
        for item in items:
            stamp = _time(item.timestamp, date=True) if item.timestamp else ""
            kind = {
                "post": "Innlegg",
                "poll": "Avstemning",
                "message": "Gruppechat",
                "comment": "Svar" if item.parent_id else "Kommentar",
            }.get(item.kind)
            subject = f"«{_preview(item.subject, 80)}»" if item.subject else None
            rows.append(
                "  " + " · ".join(filter(None, [stamp, kind, subject, _preview(item.text)]))
            )
            rows.extend(f"    Vedlegg · {file.name}" for file in item.attachments)
    if not groups and not digest.warnings:
        rows.append("Ingen nye beskjeder eller varsler.")
    return rows


def render_digest(digest: FamilyDigest) -> str:
    return _lines([*_response_lines(digest), "", *_news_lines(digest)])


def render_attachment(result: AttachmentResult) -> str:
    title = result.attachment.name
    if result.page is not None:
        title += f" · side {result.page}"
    return "\n".join(filter(None, [title, result.text, result.link, *result.warnings]))


def render_polls(report: PostReport) -> str:
    rows: list[str] = []
    for post in report.items:
        poll = post.poll
        if poll is None:
            continue
        due = (
            f"Svar innen {_time(poll.deadline, date=True)}"
            if poll.deadline
            else "Ingen kjent frist"
        )
        status = (
            "Mangler svar fra " + ", ".join(poll.pending)
            if poll.pending
            else "Sjekk svarstatus i Spond"
        )
        rows.append(" · ".join([due, post.group_name, _preview(post.title), status]))
        if poll.options:
            rows.append("  " + " / ".join(_preview(option) for option in poll.options))
        rows.extend(f"  Vedlegg · {file.name}" for file in post.attachments)
    return _lines([*rows, *report.warnings] or ["Ingen ubesvarte avstemninger."])


def render_morning(report: MorningReport) -> str:
    lines = [f"Spond · {report.day:%d.%m.%Y}", "", *_response_lines(report.digest)]
    expired = [item for item in report.deadlines if item.status == "expired"]
    if expired:
        lines.extend(["", "Utløpte svarfrister", *render_deadlines(expired).splitlines()])
    lines.extend(["", "I dag"])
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
            lines.append("  " + _preview(event.description))
    if report.transport:
        lines.extend(["", "Transport", *render_trips(report.transport).splitlines()])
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
        parts = [_KINDS[change.kind]]
        if change.person:
            parts.append(change.person)
        parts.append(_preview(change.heading))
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
    lines.extend(w for w in report.changes.warnings if w not in report.digest.warnings)
    lines.extend(report.warnings)
    if report.digest.items:
        lines.extend(["", *_news_lines(report.digest)])
    return _lines(lines)


def render_trips(trips: list[Trip]) -> str:
    rows: list[str] = []
    for trip in trips:
        when = (
            f"Avreise {_time(trip.departure, date=True)}" if trip.departure else "Reisetid mangler"
        )
        parts = [when, trip.heading, ", ".join(trip.people)]
        if trip.location:
            parts.append(trip.location)
        parts.append(f"Oppmøte {_time(trip.arrival, date=True)}")
        if trip.tentative:
            parts.append("Ikke bekreftet")
        rows.append(" · ".join(parts))
        if trip.coordination:
            rows.append("  Vurder samkjøring eller annen sjåfør · " + ", ".join(trip.coordination))
    return _lines(rows or ["Ingen turer i perioden."])


def render_coach(reports: list[CoachReport]) -> str:
    rows: list[str] = []
    for report in reports:
        event = report.event
        when = _time(event.start, date=True) if event.start else ""
        rows.append(f"{when} · {event.heading}" + (" · AVLYST" if event.cancelled else ""))
        for status, count in report.counts.items():
            if count or status in {"accepted", "declined", "unanswered"}:
                names = (report.names or {}).get(status, [])
                rows.append(
                    f"  {count} {_STATUS[status]}" + (" · " + ", ".join(names) if names else "")
                )
        if report.unresolved:
            rows.append(f"  {report.unresolved} navn kunne ikke kobles til svar.")
    return _lines(rows or ["Ingen arrangementer i perioden."])


def render_family(events: list[FamilyEvent]) -> str:
    rows: list[str] = []
    for event in events:
        parts = [_time(event.start, date=True) if event.start else "", event.heading]
        if event.location:
            parts.append(event.location)
        if event.cancelled:
            parts.append("AVLYST")
        else:
            parts.extend(f"{p.person} {_STATUS[p.status]}" for p in event.people)
        rows.append(" · ".join(parts))
    return _lines(rows or ["Ingen aktiviteter i perioden."])


def render_deadlines(items: list[Deadline]) -> str:
    rows: list[str] = []
    for item in items:
        due = "Ingen oppgitt frist"
        if item.deadline:
            action = "Utløpt" if item.status == "expired" else "Svar innen"
            due = f"{action} {_time(item.deadline, date=True)}"
        rows.append(f"{due} · {item.person} · {item.heading}")
    return _lines(rows or ["Ingen ubesvarte invitasjoner i perioden."])


def _lines(lines: list[str]) -> str:
    return "\n".join("".join(c for c in line if c.isprintable()) for line in lines)
