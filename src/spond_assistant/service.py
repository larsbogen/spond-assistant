"""Shared Spond business logic for CLI and MCP transports."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

from .api import SafeSpondAPI, close_client
from .cache import TTLCache
from .config import FamilyConfig
from .errors import ConfirmationRequiredError, NotFoundError, ReadOnlyError, UpstreamError
from .models import (
    AttendanceSummary,
    EventDetail,
    EventSummary,
    GroupSummary,
    PostSummary,
    WriteResult,
)

GROUPS_TTL = 60 * 60.0
EVENTS_TTL = 5 * 60.0
POSTS_TTL = 5 * 60.0
ATTENDANCE_TTL = 2 * 60.0


class SpondService:
    """The only layer allowed to perform Spond-specific operations."""

    def __init__(
        self,
        api: SafeSpondAPI,
        family: FamilyConfig,
        *,
        read_only: bool = True,
        cache: TTLCache | None = None,
    ) -> None:
        self.api = api
        self.family = family
        self.read_only = read_only
        self.cache = cache or TTLCache()

    async def groups(self) -> list[GroupSummary]:
        async def load() -> list[GroupSummary]:
            raw = _dict_list(await self.api.call("groups", self.api.client.get_groups))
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
        _validate_window(days, from_days)
        if person and group:
            raise NotFoundError("Choose either a person or group filter, not both.")
        member_id: str | None = None
        group_ids: list[str | None]
        if person:
            person_mapping = self.family.person(person)
            group_ids = list(person_mapping.group_ids)
            member_id = person_mapping.member_id
        elif group:
            group_ids = [self.family.group(group).id]
        else:
            group_ids = [None]
        raw_events: list[dict[str, Any]] = []
        seen: set[str] = set()
        for group_id in group_ids:
            for event in await self._events_raw(days=days, group_id=group_id, from_days=from_days):
                event_id = _required_id(event, "event")
                if event_id not in seen:
                    seen.add(event_id)
                    raw_events.append(event)
        result = [self._event_summary(event, person, member_id) for event in raw_events]
        return sorted(result, key=_event_sort_key)

    async def event(self, event_id: str) -> EventDetail:
        if not event_id.strip():
            raise NotFoundError("Event ID is required.")

        async def load() -> EventDetail:
            raw = _dict_value(
                await self.api.call("event", lambda: self.api.client.get_event(event_id.strip())),
                "event",
            )
            return self._event_detail(raw)

        return await self.cache.get_or_load(
            f"event:{event_id.strip()}", EVENTS_TTL, load, EventDetail
        )

    async def unanswered(self, person: str, days: int, from_days: int = 0) -> list[EventSummary]:
        _validate_window(days, from_days)
        mapping = self.family.person(person)
        key = f"attendance:{mapping.member_id}:{days}:{from_days}"

        async def load() -> list[EventSummary]:
            events = await self.upcoming(person=person, days=days, from_days=from_days)
            return [
                event
                for event in events
                if event.attendance is not None and event.attendance.status == "unanswered"
            ]

        return await self.cache.get_or_load(key, ATTENDANCE_TTL, load, list)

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
        _validate_window(days, from_days)
        if not query.strip():
            raise NotFoundError("Search query is required.")
        raw = await self._events_raw(days=days, group_id=None, from_days=from_days)
        needle = query.casefold()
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
        mapping = self.family.group(group)
        cache_key = f"posts:{mapping.id}"

        async def load() -> list[dict[str, Any]]:
            result = await self.api.call(
                "posts",
                lambda: self.api.client.get_posts(
                    group_id=mapping.id, max_posts=100, include_comments=True
                ),
            )
            return _dict_list(result)

        raw = await self.cache.get_or_load(cache_key, POSTS_TTL, load, list)
        cutoff = datetime.now(UTC) - since
        posts: list[PostSummary] = []
        for item in raw:
            timestamp = parse_timestamp(item.get("timestamp"))
            if timestamp is not None and timestamp < cutoff:
                continue
            posts.append(
                PostSummary(
                    id=_required_id(item, "post"),
                    group_id=mapping.id,
                    group_name=mapping.label,
                    timestamp=timestamp,
                    body=str(item.get("body") or "").strip(),
                    comment_count=len(item.get("comments") or []),
                )
            )
        return sorted(
            posts,
            key=lambda post: post.timestamp or datetime.min.replace(tzinfo=UTC),
            reverse=True,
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
        payload = {"accepted": "true" if accept else "false"}
        result = _dict_value(
            await self.api.call(
                "respond",
                lambda: self.api.client.change_response(event_id, mapping.member_id, payload),
                retry_safe=False,
            ),
            "response",
        )
        if "error" in result:
            raise UpstreamError("Spond did not confirm the attendance update.")
        expected_key = "acceptedIds" if accept else "declinedIds"
        ids = result.get(expected_key)
        if not isinstance(ids, list) or mapping.member_id not in ids:
            raise UpstreamError("Spond did not confirm the attendance update.")
        self.cache.invalidate("events:", f"event:{event_id}", "attendance:")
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
        if "error" in result:
            raise UpstreamError("Spond did not confirm the message send.")
        return WriteResult(ok=True, operation="message", status="sent")

    async def close(self) -> None:
        await close_client(self.api.client)

    async def _events_raw(
        self, *, days: int, group_id: str | None, from_days: int = 0
    ) -> list[dict[str, Any]]:
        now = datetime.now(UTC)
        minimum = now + timedelta(days=from_days)
        cache_key = f"events:{group_id or 'all'}:{days}:{from_days}"

        async def load() -> list[dict[str, Any]]:
            result = await self.api.call(
                "events",
                lambda: self.api.client.get_events(
                    min_start=minimum,
                    max_end=minimum + timedelta(days=days),
                    group_id=group_id,
                ),
            )
            return _dict_list(result)

        return await self.cache.get_or_load(cache_key, EVENTS_TTL, load, list)

    def _event_summary(
        self, raw: dict[str, Any], person: str | None, member_id: str | None
    ) -> EventSummary:
        responses = _nested_dict(raw.get("responses"))
        location = _nested_dict(raw.get("location"))
        response = None
        if person is not None and member_id is not None:
            response = AttendanceSummary(
                person=person,
                status=_attendance_status(responses, member_id),
            )
        return EventSummary(
            id=_required_id(raw, "event"),
            heading=str(raw.get("heading") or "Untitled event"),
            start=parse_timestamp(raw.get("startTimestamp")),
            end=parse_timestamp(raw.get("endTimestamp")),
            location=str(location.get("feature")) if location.get("feature") else None,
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
            response_deadline=parse_timestamp(raw.get("rsvpDate")),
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


def parse_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None


def _attendance_status(
    responses: dict[str, Any], member_id: str
) -> Literal["accepted", "declined", "unanswered", "unknown"]:
    statuses: tuple[tuple[str, Literal["accepted", "declined", "unanswered"]], ...] = (
        ("acceptedIds", "accepted"),
        ("declinedIds", "declined"),
        ("unansweredIds", "unanswered"),
    )
    for key, status in statuses:
        if member_id in (responses.get(key) or []):
            return status
    return "unknown"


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


def _validate_window(days: int, from_days: int) -> None:
    if days < 1 or days > 365:
        raise NotFoundError("Days must be between 1 and 365.")
    if from_days < 0 or from_days > 365:
        raise NotFoundError("From-days must be between 0 and 365.")


def _event_sort_key(event: EventSummary) -> datetime:
    return event.start or datetime.max.replace(tzinfo=UTC)
