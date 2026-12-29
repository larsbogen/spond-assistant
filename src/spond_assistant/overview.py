"""Pure family views. Compare instants in UTC, including on DST transition days."""

from __future__ import annotations

from datetime import UTC, datetime

from .models import BusyPeriod, Conflict, ConflictSide, Deadline, FamilyEvent
from .windows import OSLO


def deadlines(
    events: list[FamilyEvent], now: datetime, person: str | None = None
) -> list[Deadline]:
    results: list[Deadline] = []
    for event in events:
        if event.cancelled or event.start is None or event.start <= now:
            continue
        due = event.response_deadline
        for member in event.people:
            if person is not None and member.person.casefold() != person.casefold():
                continue
            if member.status != "unanswered":
                continue
            results.append(
                Deadline(
                    event_id=event.id,
                    heading=event.heading,
                    person=member.person,
                    start=event.start,
                    deadline=due,
                    status="no_deadline" if due is None else "expired" if due <= now else "open",
                )
            )
    return sorted(
        results,
        key=lambda item: (
            {"open": 0, "no_deadline": 1, "expired": 2}[item.status],
            item.deadline or item.start,
            item.start,
            item.person,
        ),
    )


def conflicts(
    events: list[FamilyEvent],
    busy: list[BusyPeriod],
    now: datetime,
) -> list[Conflict]:
    slots: list[tuple[datetime, datetime, ConflictSide, bool]] = []
    for event in events:
        if event.cancelled or event.start is None or event.end is None or event.end <= now:
            continue
        members = [p for p in event.people if p.status in {"accepted", "unanswered"}]
        if not members:
            continue
        slots.append(
            (
                (event.meeting_time or event.start).astimezone(UTC),
                event.end.astimezone(UTC),
                ConflictSide(
                    event_id=event.id, heading=event.heading, people=[p.person for p in members]
                ),
                all(p.status == "unanswered" for p in members),
            )
        )
    for entry in busy:
        slots.append(
            (
                entry.start.astimezone(UTC),
                entry.end.astimezone(UTC),
                ConflictSide(event_id=None, heading=entry.heading, people=[]),
                False,
            )
        )
    slots.sort(key=lambda slot: slot[0])
    result: list[Conflict] = []
    for index, (start, end, first, tentative) in enumerate(slots):
        for j in range(index + 1, len(slots)):
            other_start, other_end, second, other_tentative = slots[j]
            if other_start >= end:
                break
            if first.event_id is None and second.event_id is None:
                continue
            until = min(end, other_end)
            if until > max(now, start, other_start):
                result.append(
                    Conflict(
                        first=first,
                        second=second,
                        start=other_start.astimezone(OSLO),
                        end=until.astimezone(OSLO),
                        tentative=tentative or other_tentative,
                    )
                )
    return result
