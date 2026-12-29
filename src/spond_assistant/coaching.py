"""An invitation is the boundary for both coach views and Trenas files."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from .errors import IncompleteResultsError
from .models import EventSummary, LocalTime, OutputModel

KEYS = {
    "acceptedIds": "accepted",
    "declinedIds": "declined",
    "unansweredIds": "unanswered",
    "waitinglistIds": "waiting",
}


class Member(BaseModel):
    id: str = Field(min_length=1)
    firstName: str = ""
    lastName: str | None = None
    roles: list[str] = Field(default_factory=list[str])

    @property
    def name(self) -> str:
        return f"{self.firstName} {self.lastName or ''}".strip()


class Role(BaseModel):
    id: str
    name: str


class Team(BaseModel):
    id: str
    name: str
    members: list[Member] = Field(default_factory=list[Member])
    roles: list[Role] = Field(default_factory=list[Role])


class Invitation(BaseModel):
    responses: dict[str, list[str]]
    members: dict[str, Member]
    directory_ids: set[str]
    roles: list[Role]

    @classmethod
    def parse(cls, raw: dict[str, Any], group: dict[str, Any]) -> Invitation:
        if raw.get("participantsHidden") or not isinstance(raw.get("responses"), dict):
            raise IncompleteResultsError("Deltakerlisten er skjult eller mangler.")
        try:
            team = Team.model_validate(group)
            invitees = (
                Team.model_validate({"name": team.name, **raw["recipients"]["group"]})
                if raw.get("recipients") and raw["recipients"].get("group")
                else None
            )
            if invitees and invitees.id != team.id:
                raise IncompleteResultsError("Feil gruppe for arrangementet.")
            # Strip all contact fields at the boundary. The directory's roles
            # take precedence over a shorter embedded event record.
            members: dict[str, Member] = {}
            for source in (invitees, team):
                if source:
                    if len({m.id for m in source.members}) != len(source.members):
                        raise IncompleteResultsError("Flere medlemmer har samme ID.")
                    members.update((m.id, m) for m in source.members)
            responses: dict[str, list[str]] = raw["responses"]
            lists = {k: v for k, v in responses.items() if k.endswith("Ids")}
            if not any(k in lists for k in KEYS):
                raise IncompleteResultsError("Spond mangler svarlister.")
            return cls(
                responses=lists,
                members=members,
                directory_ids={m.id for m in team.members},
                roles=team.roles,
            )
        except (ValidationError, TypeError, AttributeError, KeyError) as exc:
            raise IncompleteResultsError("Kunne ikke lese deltakerlisten.") from exc

    def statuses(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for key, ids in self.responses.items():
            for mid in ids:
                result[mid] = "unknown" if mid in result else KEYS.get(key, "unknown")
        return result

    def confirmed_invitees(self) -> set[str]:
        # A new metadata field ending in "Ids" is not proof of an invitation.
        return {mid for key in KEYS for mid in self.responses.get(key, [])}


class CoachReport(OutputModel):
    event: EventSummary
    counts: dict[str, int]
    names: dict[str, list[str]] | None
    unresolved: int


def coach_report(event: EventSummary, invitation: Invitation, names: bool) -> CoachReport:
    grouped: dict[str, list[str]] = {k: [] for k in [*KEYS.values(), "unknown"]}
    statuses = invitation.statuses()
    invited = invitation.confirmed_invitees()
    counts = Counter(statuses.values())
    unresolved = 0
    for mid, status in statuses.items():
        member = invitation.members.get(mid)
        if mid not in invited or not member or not member.name:
            unresolved += 1
        elif names:
            grouped[status].append(member.name)
    return CoachReport(
        event=event,
        counts={k: counts[k] for k in grouped},
        names={k: sorted(v, key=str.casefold) for k, v in grouped.items()} if names else None,
        unresolved=unresolved,
    )


class TrenasEvent(OutputModel):
    id: str
    heading: str
    cancelled: Literal[False] = False
    startTimestamp: LocalTime
    endTimestamp: LocalTime | None
    recipients: dict[str, Team]
    responses: dict[str, list[str]]


class TrenasFile(OutputModel):
    version: Literal[1] = 1
    fetchedAt: LocalTime
    event: TrenasEvent


def trenas_file(event: EventSummary, invitation: Invitation, fetched: datetime) -> TrenasFile:
    if (
        event.cancelled
        or not event.group_id
        or not event.group_name
        or not event.start
        or (event.end and event.end <= event.start)
    ):
        raise IncompleteResultsError("Kontroller gruppe, avlysning og tid før eksport.")
    statuses = invitation.statuses()
    if not statuses or "unknown" in statuses.values():
        raise IncompleteResultsError("Ufullstendig eller motstridende svarliste.")
    members: list[Member] = []
    for mid in sorted(statuses):
        member = invitation.members.get(mid)
        # Trenas treats a directory member without roles as a player. An
        # abbreviated embedded record alone cannot establish that role.
        if mid not in invitation.directory_ids or member is None or not member.name:
            raise IncompleteResultsError("En invitert person mangler i medlemslisten.")
        members.append(member)
    roles = {role for m in members for role in m.roles}
    team = Team(
        id=event.group_id,
        name=event.group_name,
        members=members,
        roles=[r for r in invitation.roles if r.id in roles],
    )
    return TrenasFile(
        fetchedAt=fetched,
        event=TrenasEvent(
            id=event.id,
            heading=event.heading,
            startTimestamp=event.start,
            endTimestamp=event.end,
            recipients={"group": team},
            responses={k: invitation.responses.get(k, []) for k in KEYS},
        ),
    )
