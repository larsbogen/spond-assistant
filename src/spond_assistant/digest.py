"""Combine the current response state with recent, read-only family activity."""

from __future__ import annotations

from datetime import UTC, datetime

from . import overview
from .communications import Communications
from .errors import SpondAssistantError
from .models import FamilyDigest, FamilyEvent, FeedItem, ResponseNeeded
from .wall import WallSnapshot


def _needs(
    events: list[FamilyEvent], wall: WallSnapshot, alerts: list[FeedItem], now: datetime
) -> list[ResponseNeeded]:
    reminders = {
        (a.group_id, "post" if a.post_id else "event", a.post_id or a.event_id or a.id): a
        for a in reversed(alerts)
        if a.kind == "reminder"
    }
    needs: list[ResponseNeeded] = []
    groups = {event.id: (event.group_id or "", event.group_name) for event in events}
    for item in overview.deadlines(events, now):
        if item.status == "expired":
            continue
        gid, label = groups[item.event_id]
        needs.append(
            ResponseNeeded(
                kind="invitation",
                id=item.event_id,
                group_name=label,
                heading=item.heading,
                person=item.person,
                deadline=item.deadline,
                start=item.start,
                reminded=(gid, "event", item.event_id) in reminders,
            )
        )
    # The current status supersedes old reminders, including after cancellation or a reply.
    for event in events:
        if (
            event.cancelled
            or (event.start and event.start <= now)
            or any(p.status != "unknown" for p in event.people)
        ):
            reminders.pop((event.group_id or "", "event", event.id), None)
    for thread in wall.threads:
        post = thread.post
        poll = post.poll
        if not poll:
            continue
        reminder = reminders.pop((post.group_id, "post", post.id), None)
        if poll.status not in {"pending", "unknown"}:
            continue
        for alias in poll.pending or (None,):
            needs.append(
                ResponseNeeded(
                    kind="poll",
                    id=post.id,
                    group_name=post.group_name,
                    heading=post.title,
                    person=alias,
                    deadline=poll.deadline,
                    status="pending" if alias else "unknown",
                    reminded=reminder is not None,
                )
            )
    for (_, _, key), reminder in reminders.items():
        needs.append(
            ResponseNeeded(
                kind="reminder",
                id=key,
                group_name=reminder.group_name,
                heading=" · ".join(filter(None, [reminder.text, reminder.subject])),
                status="unknown",
                reminded=True,
            )
        )
    far = datetime.max.replace(tzinfo=UTC)
    return sorted(
        needs, key=lambda n: (n.deadline or far, n.start or far, n.heading, n.person or "")
    )


def _subject(value: str) -> str:
    line = " ".join(value.split())
    return line if len(line) <= 80 else line[:79] + "…"


def _with_subject(
    item: FeedItem,
    events: dict[tuple[str | None, str], str],
    posts: dict[tuple[str, str], str],
) -> FeedItem:
    subject = None
    if item.event_id:
        subject = events.get((item.group_id, item.event_id))
    elif item.post_id:
        subject = posts.get((item.group_id, item.post_id))
    if subject and subject not in item.text:
        return item.model_copy(update={"subject": subject})
    return item


async def family_digest(
    communications: Communications,
    wall: WallSnapshot,
    events: list[FamilyEvent],
    now: datetime,
    since: datetime,
    *,
    event_warning: str | None = None,
) -> FamilyDigest:
    warnings = wall.warnings(since, open_polls=True)
    if event_warning:
        warnings.append(event_warning)
    items: list[FeedItem] = []
    event_titles = {(e.group_id, e.id): _subject(e.heading) for e in events}
    post_titles = {
        (t.post.group_id, t.post.id): _subject(t.post.title or t.post.body) for t in wall.threads
    }
    posts: set[tuple[str, str]] = set()
    comments: set[tuple[str, str, str]] = set()
    for thread in wall.threads:
        post = thread.post
        if post.timestamp and post.timestamp >= since:
            posts.add((post.group_id, post.id))
            parts = [post.title, post.body]
            if post.poll and post.poll.options:
                parts.append(" / ".join(post.poll.options))
            items.append(
                FeedItem(
                    kind="poll" if post.poll else "post",
                    id=post.id,
                    post_id=post.id,
                    group_id=post.group_id,
                    group_name=post.group_name,
                    timestamp=post.timestamp,
                    attachments=post.attachments,
                    text=" · ".join(filter(None, parts)),
                )
            )
        # Recent replies can belong to a post published well before the cutoff.
        for comment in thread.comments:
            if not comment.timestamp:
                warnings.append("Kommentarer uten gyldig tidspunkt er utelatt.")
            elif comment.timestamp >= since:
                items.append(_with_subject(comment, event_titles, post_titles))
                comments.add((post.group_id, post.id, comment.id))
    alerts: list[FeedItem] = []
    try:
        updates = await communications.updates(since)
        warnings.extend(updates.warnings)
        alerts = [_with_subject(a, event_titles, post_titles) for a in updates.items]
    except SpondAssistantError as exc:
        warnings.append(f"Kunne ikke hente varsler og purringer. {exc}")
    for item in alerts:
        if item.kind == "reminder":
            continue
        if item.post_id:
            if (item.group_id, item.post_id, item.id) in comments:
                continue
            if item.kind == "notification" and (item.group_id, item.post_id) in posts:
                continue
        items.append(item)
    try:
        messages = await communications.recent_messages(since)
        items.extend(messages.items)
        warnings.extend(messages.warnings)
    except SpondAssistantError as exc:
        warnings.append(f"Kunne ikke hente gruppechat. {exc}")
    items.sort(key=lambda item: item.timestamp or since, reverse=True)
    return FamilyDigest(
        since=since,
        needs_response=_needs(events, wall, alerts, now),
        items=items,
        warnings=list(dict.fromkeys(warnings)),
    )
