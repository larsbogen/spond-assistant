"""Shared Spond business logic for CLI and MCP transports."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal, cast

from . import calendar, coaching, overview, todoist, transport
from .api import SafeSpondAPI, close_client
from .attachments import chat_key, read_attachment, validate_reference
from .cache import TTLCache
from .communications import Communications
from .config import FamilyConfig
from .digest import family_digest
from .errors import (
    ConfigurationError,
    ConfirmationRequiredError,
    IncompleteResultsError,
    NotFoundError,
    ReadOnlyError,
    SpondAssistantError,
    UnconfirmedWriteError,
    UpstreamError,
    UpstreamTimeoutError,
)
from .history import History
from .models import (
    AttachmentResult,
    AttendanceSummary,
    BusyPeriod,
    ChangeReport,
    Conflict,
    Deadline,
    EventDetail,
    EventSummary,
    FamilyDigest,
    FamilyEvent,
    FeedResult,
    GroupSummary,
    MorningReport,
    PostReport,
    PostSummary,
    PostThread,
    Trip,
    WriteResult,
)
from .wall import POSTS_TTL as POSTS_TTL
from .wall import Wall, WallSnapshot
from .windows import OSLO, PAGE_SIZE, Window, fetch_pages, parse_timestamp

GROUPS_TTL = 60 * 60.0
ATTENDANCE_TTL = 2 * 60.0
EVENTS_TTL = ATTENDANCE_TTL


class SpondService:
    """The only layer allowed to perform Spond-specific operations."""

    def __init__(
        self,
        api: SafeSpondAPI,
        family: FamilyConfig,
        *,
        read_only: bool = True,
        cache: TTLCache | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        state_dir: Path | None = None,
        account: str = "",
        todoist_token: str = "",
        todoist_project: str | None = None,
    ) -> None:
        self.api = api
        self.family = family
        self.read_only = read_only
        self.cache = cache or TTLCache()
        self.wall = Wall(api, self.cache, family)
        self.communications = Communications(api, self.cache, family)
        self._attachment_lock = asyncio.Lock()
        self.clock = clock
        self.history = History(state_dir, account, family)
        self.todoist_token = todoist_token
        self.todoist_project = todoist_project
        self.labels = {g.id: g.label for g in family.groups.values()}

    async def directory(self) -> list[dict[str, Any]]:
        """Transient data for setup and invitation lookups. Keep the full roster private."""
        return _dict_list(await self.api.call("groups", self.api.client.get_groups))

    async def groups(self) -> list[GroupSummary]:
        async def load() -> list[GroupSummary]:
            raw = await self.directory()
            return [
                GroupSummary(
                    id=_required_id(group, "group"),
                    name=str(group.get("name") or "Unnamed group"),
                    member_count=len(group.get("members") or []),
                )
                for group in raw
            ]

        return await self.cache.get_or_load("groups", GROUPS_TTL, load, list)

    async def events(self, person: str, days: int) -> list[EventSummary]:
        return await self.upcoming(days=days, person=person)

    async def upcoming(
        self,
        *,
        days: int,
        person: str | None = None,
        group: str | None = None,
        from_days: int = 0,
    ) -> list[EventSummary]:
        """List events with stable configured identity filters."""
        window = Window.upcoming(self.clock(), days, from_days)
        if person is not None and group is not None:
            raise NotFoundError("Choose either a person or group filter, not both.")
        mapping = self.family.person(person) if person is not None else None
        group_ids: list[str | None]
        if mapping:
            group_ids = list(mapping.group_ids)
        else:
            group_ids = [self.family.group(group).id if group is not None else None]
        result: dict[str, EventSummary] = {}
        for group_id in group_ids:
            member = mapping.member_for(group_id) if mapping and group_id else None
            for event in await self._events_raw(window, group_id):
                summary = self._event_summary(event, person, member, group_id)
                result[summary.id] = summary
        return sorted(result.values(), key=_event_sort_key)

    async def event(self, event_id: str) -> EventDetail:
        event_id = event_id.strip()
        if not event_id or event_id in {".", ".."}:
            raise NotFoundError("Event ID is required.")

        # SDK list rows already carry the event details. Look across fresh pages
        # from every group before asking for an event outside those windows.
        cached = self.cache.find_in_maps("events:", event_id)
        if cached is not None:
            return self._event_detail(_dict_value(cached, "event"))

        async def load() -> EventDetail:
            raw = _dict_value(
                await self.api.call("event", lambda: self.api.client.get_event(event_id)),
                "event",
            )
            if _required_id(raw, "event") != event_id:
                raise UpstreamError("Spond returned a different event.")
            return self._event_detail(raw)

        return await self.cache.get_or_load(f"event:{event_id}", ATTENDANCE_TTL, load, EventDetail)

    async def unanswered(self, person: str, days: int, from_days: int = 0) -> list[EventSummary]:
        events = await self.upcoming(person=person, days=days, from_days=from_days)
        now = self.clock()
        pending = [
            event
            for event in events
            if not event.cancelled
            and event.attendance is not None
            and event.attendance.status == "unanswered"
            and event.start is not None
            and event.start > now
            and (event.response_deadline is None or event.response_deadline > now)
        ]
        return sorted(
            pending, key=lambda e: e.response_deadline or datetime.max.replace(tzinfo=UTC)
        )

    async def attendance(
        self, *, person: str | None, days: int, from_days: int = 0
    ) -> list[EventSummary]:
        """Compatibility attendance view for one or all configured people."""
        if person:
            return await self.unanswered(person, days, from_days)
        combined: list[EventSummary] = []
        seen: set[tuple[str, str]] = set()
        for alias in self.family.people:
            for event in await self.unanswered(alias, days, from_days):
                key = (event.id, alias.casefold())
                if key not in seen:
                    seen.add(key)
                    combined.append(event)
        return sorted(combined, key=_event_sort_key)

    async def search(self, query: str, days: int, from_days: int = 0) -> list[EventSummary]:
        window = Window.upcoming(self.clock(), days, from_days)
        if not query.strip():
            raise NotFoundError("Search query is required.")
        raw = await self._events_raw(window, None)
        needle = query.strip().casefold()
        matches = [
            event
            for event in raw
            if needle in str(event.get("heading") or "").casefold()
            or needle in str(event.get("description") or "").casefold()
        ]
        return sorted(
            [self._event_summary(event, None, None) for event in matches],
            key=_event_sort_key,
        )

    async def posts(self, group: str, since: timedelta) -> list[PostSummary]:
        if since <= timedelta(0):
            raise NotFoundError("Since duration must be positive.")
        gid = self.family.group(group).id
        now = self.clock()
        return (await self.wall.read(now, group_id=gid)).recent(now - since)

    async def recent_posts(self, group: str | None, days: int, limit: int) -> PostReport:
        gid = self.family.group(group).id if group is not None else None
        now = self.clock()
        cutoff = now - timedelta(days=days)
        wall = await self.wall.read(now, group_id=gid)
        posts = [t.post for t in wall.threads if t.post.timestamp and t.post.timestamp >= cutoff]
        warnings = wall.warnings(cutoff)
        if len(posts) > limit:
            warnings.append(f"Viser {limit} av {len(posts)} hentede innlegg og avstemninger.")
        return PostReport(items=posts[:limit], warnings=warnings)

    async def polls(self, group: str | None = None) -> PostReport:
        gid = self.family.group(group).id if group is not None else None
        now = self.clock()
        wall = await self.wall.read(now, group_id=gid, polls_only=True)
        items = [
            t.post
            for t in wall.threads
            if t.post.poll and t.post.poll.status in {"pending", "unknown"}
        ]
        items.sort(
            key=lambda p: (p.poll.deadline if p.poll else None) or datetime.max.replace(tzinfo=UTC)
        )
        return PostReport(items=items, warnings=wall.warnings(now, open_polls=True))

    async def post_comments(self, post_id: str) -> PostThread:
        wall = await self.wall.read(self.clock())
        threads = [t for t in wall.threads if t.post.id == post_id]
        if len(threads) != 1:
            raise NotFoundError(
                "Fant ikke ett entydig innlegg blant de nyeste innleggene og avstemningene."
            )
        return threads[0]

    async def chats(self, group: str | None = None) -> FeedResult:
        return await self.communications.chats(group)

    async def messages(self, chat_id: str) -> FeedResult:
        return await self.communications.messages(chat_id)

    async def attachment(self, identifier: str, *, page: int | None = None) -> AttachmentResult:
        """Recheck membership and locate the same file in a fresh, scoped listing."""
        key = validate_reference(identifier, page)
        async with self._attachment_lock:
            if key:
                self.cache.invalidate("chats")
                chats = [c for c in (await self.chats()).items if chat_key(c.group_id, c.id) == key]
                if len(chats) != 1:
                    raise NotFoundError("Fant ikke vedleggets gruppechat i Spond.")
                messages = await self.messages(chats[0].id)
                files = [a for message in messages.items for a in message.attachments]
            else:
                self.cache.invalidate("posts:")
                wall = await self.wall.read(self.clock(), partial=True)
                if identifier.startswith("post:"):
                    files = [a for t in wall.threads for a in t.post.attachments]
                else:
                    files = [a for t in wall.threads for c in t.comments for a in c.attachments]
                if wall.failures and not any(a.id == identifier for a in files):
                    raise IncompleteResultsError(" ".join(wall.failures))
            matches = [a for a in files if a.id == identifier]
            if len(matches) != 1:
                raise NotFoundError("Fant ikke vedlegget i de nyeste innleggene eller meldingene.")
            return await read_attachment(self.api, matches[0], page)

    async def updates(self, since_hours: int = 24, group: str | None = None) -> FeedResult:
        return await self.communications.updates(_since(self.clock(), since_hours), group)

    async def digest(self, since_hours: int = 24) -> FamilyDigest:
        now = self.clock()
        since = _since(now, since_hours)
        warning = None
        try:
            events = await self._family_events(Window.upcoming(now, 30))
        except SpondAssistantError as exc:
            events = []
            warning = f"Kunne ikke hente invitasjoner. {exc}"
        wall = await self.wall.read(now, partial=True)
        return await family_digest(
            self.communications, wall, events, now, since, event_warning=warning
        )

    async def respond(
        self,
        event_id: str,
        person: str,
        *,
        accept: bool,
        confirm: bool,
    ) -> WriteResult:
        self._require_write(confirm)
        mapping = self.family.person(person)
        event_id = event_id.strip()
        if not event_id or any(c in event_id for c in "/?#") or event_id in {".", ".."}:
            raise NotFoundError("Invalid event ID.")
        member_id = mapping.member_id
        if mapping.member_ids:
            group = (await self.event(event_id)).group_id
            if group is None or group not in mapping.group_ids:
                raise ConfigurationError("Cannot determine the member for this event.")
            member_id = mapping.member_for(group)
        payload = {"accepted": "true" if accept else "false"}
        try:
            result = _dict_value(
                await self.api.call(
                    "respond",
                    lambda: self.api.client.change_response(event_id, member_id, payload),
                    retry_safe=False,
                ),
                "response",
            )
        except (UpstreamError, UpstreamTimeoutError) as exc:
            raise UnconfirmedWriteError(
                "Attendance update unconfirmed. Check Spond before retrying."
            ) from exc
        finally:
            self.cache.invalidate("events:", f"event:{event_id}", "attendance:")
        if "error" in result or _attendance_status(result, member_id) != (
            "accepted" if accept else "declined"
        ):
            raise UnconfirmedWriteError(
                "Attendance update unconfirmed. Check Spond before retrying."
            )
        return WriteResult(
            ok=True,
            operation="respond",
            status="accepted" if accept else "declined",
        )

    async def message(self, recipient: str, text: str, *, confirm: bool) -> WriteResult:
        self._require_write(confirm)
        if not text.strip():
            raise NotFoundError("Message text cannot be empty.")
        target = self.family.recipient(recipient)
        try:
            result = _dict_value(
                await self.api.call(
                    "message",
                    lambda: self.api.client.send_message(
                        text=text,
                        user=target.member_id,
                        group_uid=target.group_id,
                    ),
                    retry_safe=False,
                ),
                "message response",
            )
        except (UpstreamError, UpstreamTimeoutError) as exc:
            raise UnconfirmedWriteError(
                "Message unconfirmed. Check Spond before retrying."
            ) from exc
        identifier = result.get("id")
        if (
            "error" in result
            or result.get("success") is False
            or result.get("ok") is False
            or not isinstance(identifier, str)
            or not identifier.strip()
        ):
            raise UnconfirmedWriteError("Message unconfirmed. Check Spond before retrying.")
        return WriteResult(ok=True, operation="message", status="sent")

    async def _team(self, group_id: str) -> dict[str, Any]:
        teams = [g for g in await self.directory() if g.get("id") == group_id]
        if len(teams) != 1:
            raise NotFoundError("Kunne ikke identifisere gruppen i Spond.")
        return teams[0]

    async def coach(
        self, group: str, days: int = 7, *, names: bool = False
    ) -> list[coaching.CoachReport]:
        mapping = self.family.group(group)
        rows = await self._events_raw(Window.upcoming(self.clock(), days), mapping.id)
        if not rows:
            return []
        team = await self._team(mapping.id)
        reports = [
            coaching.coach_report(
                self._event_summary(row, None, None, mapping.id),
                coaching.Invitation.parse(row, team),
                names,
            )
            for row in rows
        ]
        return sorted(reports, key=lambda report: _event_sort_key(report.event))

    async def trenas(self, group: str, event_id: str) -> coaching.TrenasFile:
        mapping = self.family.group(group)
        # A snapshot is a one-time handoff. Fetch fresh data, not the last list.
        if not event_id.strip() or event_id in {".", ".."}:
            raise NotFoundError("Event ID is required.")
        raw = _dict_value(
            await self.api.call("event", lambda: self.api.client.get_event(event_id)), "event"
        )
        event = self._event_summary(raw, None, None)
        if event.id != event_id or event.group_id != mapping.id:
            raise NotFoundError("Arrangementet stemmer ikke med valgt gruppe.")
        if raw.get("endTimestamp") is not None and event.end is None:
            raise IncompleteResultsError("Arrangementet har ugyldig sluttid.")
        team = await self._team(mapping.id)
        return coaching.trenas_file(event, coaching.Invitation.parse(raw, team), self.clock())

    async def family_events(self, days: int = 7) -> list[FamilyEvent]:
        return await self._family_events(Window.upcoming(self.clock(), days))

    async def _family_events(self, window: Window) -> list[FamilyEvent]:
        if not self.family.people:
            raise ConfigurationError("No family members configured. Run spond setup.")
        groups: dict[str, list[tuple[str, str]]] = {}
        for alias, mapping in self.family.people.items():
            for group_id in mapping.group_ids:
                groups.setdefault(group_id, []).append((alias, mapping.member_for(group_id)))
        result: dict[str, FamilyEvent] = {}
        for group_id, members in groups.items():
            for raw in await self._events_raw(window, group_id):
                summary = self._event_summary(raw, None, None, group_id)
                responses = _nested_dict(raw.get("responses"))
                people = [
                    AttendanceSummary(person=name, status=_attendance_status(responses, member))
                    for name, member in members
                ]
                previous = result.get(summary.id)
                if previous:
                    known = {p.person: p for p in previous.people}
                    known.update(
                        (p.person, p)
                        for p in people
                        if p.person not in known or known[p.person].status == "unknown"
                    )
                    people = list(known.values())
                result[summary.id] = FamilyEvent(
                    **summary.model_dump(),
                    people=people,
                    description=str(raw.get("description") or "").strip() or None,
                )
        return sorted(result.values(), key=_event_sort_key)

    async def deadlines(self, days: int = 30, person: str | None = None) -> list[Deadline]:
        if person is not None:
            self.family.person(person)
        return overview.deadlines(await self.family_events(days), self.clock(), person)

    async def conflicts(
        self, days: int = 7, busy: list[BusyPeriod] | None = None
    ) -> list[Conflict]:
        now = self.clock()
        window = Window.upcoming(now, days)
        return overview.conflicts(await self._family_events(window), busy or [], now)

    async def travel(
        self,
        days: int = 7,
        *,
        minutes: int | None = None,
        buffer: int | None = None,
        busy: list[BusyPeriod] | None = None,
    ) -> list[Trip]:
        events = await self.family_events(days)
        return transport.plan(
            events, self.family.transport, self.clock(), busy or [], minutes, buffer
        )

    async def calendar(self, days: int = 30, *, tentative: bool = False) -> calendar.CalendarExport:
        return calendar.calendar_export(await self.family_events(days), self.clock(), tentative)

    async def todoist_suggestions(self) -> list[todoist.Suggestion]:
        deadlines = await self.deadlines() if self.family.people else []
        now = self.clock()
        wall = await self.wall.read(now)
        recent = wall.recent(now - timedelta(days=7))
        polls = [t.post for t in wall.threads if t.post.poll]
        return todoist.suggest(deadlines, recent, self.todoist_project, polls=polls)

    async def todoist_create(self, key: str, *, confirm: bool) -> todoist.TaskReceipt:
        self._require_write(confirm)
        if not self.todoist_token:
            raise ConfigurationError("TODOIST_API_TOKEN mangler.")
        # Never send a cached prompt that has since changed or been answered.
        self.cache.invalidate("events:", "posts:")
        items = await self.todoist_suggestions()
        for item in items:
            if item.key == key and (not item.due or item.due > self.clock()):
                return await todoist.create(item, self.todoist_token)
        raise NotFoundError("Forslaget er endret eller utgått. Hent nye forslag.")

    def _changes(
        self,
        view: Literal["morning", "changes"],
        now: datetime,
        until: datetime,
        events: list[FamilyEvent],
        wall: WallSnapshot,
    ) -> ChangeReport:
        try:
            posts = wall.recent(now - timedelta(days=7))
        except IncompleteResultsError as exc:
            return self.history.compare(view, now, until, events, [], post_error=str(exc))
        return self.history.compare(view, now, until, events, posts)

    async def changes(self) -> ChangeReport:
        now = self.clock()
        window = Window.upcoming(now, 30)
        events = await self._family_events(window)
        return self._changes(
            "changes", now, window.stop, events, await self.wall.read(now, partial=True)
        )

    async def morning(self, busy: list[BusyPeriod] | None = None) -> MorningReport:
        now = self.clock()
        day = now.astimezone(OSLO).date()
        midnight = datetime.combine(day, time.min, OSLO)
        tomorrow = (midnight + timedelta(days=1)).astimezone(UTC)
        window = Window.upcoming(midnight, 30)
        events = await self._family_events(window)
        today = [
            e
            for e in events
            if e.start and (e.meeting_time or e.start) < tomorrow and (e.end or e.start) > now
        ]
        warnings: list[str] = []
        if any(p.status == "unknown" for e in today for p in e.people):
            warnings.append("Ukjent svarstatus er ikke regnet som bekreftet deltakelse.")
        if any(e.end is None and not e.cancelled for e in today):
            warnings.append("Aktiviteter uten sluttid er utelatt fra kollisjonssjekken.")
        wall = await self.wall.read(now, partial=True)
        digest = await family_digest(
            self.communications, wall, events, now, now - timedelta(hours=24)
        )
        return MorningReport(
            digest=digest,
            day=day,
            today=today,
            deadlines=[
                item
                for item in overview.deadlines(events, now)
                if (item.deadline or item.start) < tomorrow
            ],
            conflicts=overview.conflicts(today, busy or [], now),
            transport=transport.plan(today, self.family.transport, now, busy or []),
            changes=self._changes("morning", now, window.stop, events, wall),
            warnings=warnings,
        )

    async def close(self) -> None:
        await close_client(self.api.client)

    async def _events_raw(self, window: Window, group_id: str | None) -> list[dict[str, Any]]:
        cover = window.covering_days()
        cache_key = f"events:{group_id!r}:{cover.start.date()}:{cover.stop.date()}"

        async def fetch(bounds: Window) -> list[dict[str, Any]]:
            result = await self.api.call(
                "events",
                lambda: self.api.client.get_events(
                    min_start=bounds.start,
                    max_start=bounds.stop,
                    group_id=group_id,
                    max_events=PAGE_SIZE,
                ),
            )
            return _dict_list(result)

        async def load() -> dict[str, dict[str, Any]]:
            rows: dict[str, dict[str, Any]] = {}
            for row in await fetch_pages(cover, fetch):
                if group_id and _group_id(row) not in (None, group_id):
                    raise IncompleteResultsError("Spond returned an event for a different group.")
                if parse_timestamp(row.get("startTimestamp")) is None:
                    raise IncompleteResultsError(
                        "Spond returned an event without a valid start time."
                    )
                if group_id and not _group_id(row):
                    row = {**row, "groupId": group_id}
                rows[_required_id(row, "event")] = row
            return rows

        # All event rows contain response lists. Keep a single freshness boundary.
        indexed = await self.cache.get_or_load(cache_key, EVENTS_TTL, load, dict)
        return [
            row
            for row in indexed.values()
            if (start := parse_timestamp(row.get("startTimestamp"))) is not None
            and window.start <= start < window.stop
        ]

    def _event_summary(
        self,
        raw: dict[str, Any],
        person: str | None,
        member_id: str | None,
        group_id: str | None = None,
    ) -> EventSummary:
        responses = _nested_dict(raw.get("responses"))
        location = _nested_dict(raw.get("location"))
        response = None
        if person is not None and member_id is not None:
            response = AttendanceSummary(
                person=person,
                status=_attendance_status(responses, member_id),
            )
        group_id = group_id or _group_id(raw)
        return EventSummary(
            group_id=group_id,
            group_name=self.labels.get(group_id) if group_id else None,
            response_deadline=_deadline(raw),
            meeting_time=parse_timestamp(raw.get("meetupTimestamp") or raw.get("meetingTimestamp")),
            id=_required_id(raw, "event"),
            heading=str(raw.get("heading") or "Untitled event"),
            start=parse_timestamp(raw.get("startTimestamp")),
            end=parse_timestamp(raw.get("endTimestamp")),
            location=str(location.get("feature") or location.get("address") or "").strip() or None,
            cancelled=bool(raw.get("cancelled", False)),
            attendance=response,
        )

    def _event_detail(self, raw: dict[str, Any]) -> EventDetail:
        summary = self._event_summary(raw, None, None)
        location = _nested_dict(raw.get("location"))
        responses = _nested_dict(raw.get("responses"))
        return EventDetail(
            **summary.model_dump(),
            description=str(raw.get("description") or "").strip() or None,
            address=str(location.get("address")) if location.get("address") else None,
            latitude=_optional_float(location.get("latitude")),
            longitude=_optional_float(location.get("longitude")),
            accepted_count=len(responses.get("acceptedIds") or []),
            declined_count=len(responses.get("declinedIds") or []),
            unanswered_count=len(responses.get("unansweredIds") or []),
        )

    def _require_write(self, confirm: bool) -> None:
        if self.read_only:
            raise ReadOnlyError(
                "Write blocked: read-only mode is enabled. Set SPOND_READ_ONLY=false."
            )
        if confirm is not True:
            raise ConfirmationRequiredError("Write blocked: explicit confirmation is required.")


def _group_id(raw: dict[str, Any]) -> str | None:
    group = _nested_dict(_nested_dict(raw.get("recipients")).get("group"))
    identifier = group.get("id") or raw.get("groupId")
    return identifier if isinstance(identifier, str) else None


def _deadline(raw: dict[str, Any]) -> datetime | None:
    value = raw.get("rsvpDate")
    deadline = parse_timestamp(value)
    if value and deadline is None:
        raise IncompleteResultsError("Invalid response deadline from Spond.")
    return deadline


def _attendance_status(
    responses: dict[str, Any], member_id: str
) -> Literal["accepted", "declined", "unanswered", "waiting", "unknown"]:
    statuses: dict[str, Literal["accepted", "declined", "unanswered", "waiting"]] = {
        "acceptedIds": "accepted",
        "declinedIds": "declined",
        "unansweredIds": "unanswered",
        "waitinglistIds": "waiting",
    }
    matches: list[Literal["accepted", "declined", "unanswered", "waiting"]] = [
        status
        for key, status in statuses.items()
        if isinstance(responses.get(key), list) and member_id in responses[key]
    ]
    return matches[0] if len(matches) == 1 else "unknown"


def _dict_list(value: object) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise UpstreamError("Spond returned an unexpected list response.")
    items = cast(list[object], value)
    if not all(isinstance(item, dict) for item in items):
        raise UpstreamError("Spond returned an unexpected list response.")
    return cast(list[dict[str, Any]], value)


def _dict_value(value: object, kind: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise UpstreamError(f"Spond returned an unexpected {kind} response.")
    return cast(dict[str, Any], value)


def _nested_dict(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _required_id(value: dict[str, Any], kind: str) -> str:
    identifier = value.get("id")
    if not isinstance(identifier, str) or not identifier:
        raise UpstreamError(f"Spond returned a {kind} without a stable ID.")
    return identifier


def _optional_float(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def _event_sort_key(event: EventSummary) -> datetime:
    return event.start or datetime.max.replace(tzinfo=UTC)


def _since(now: datetime, hours: int) -> datetime:
    if not 1 <= hours <= 336:
        raise NotFoundError("Velg mellom 1 og 336 timer.")
    return now - timedelta(hours=hours)
