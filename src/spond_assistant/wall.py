"""Separate account-wide post and poll pages, scoped to configured groups before caching."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, cast

from .api import SafeSpondAPI
from .attachments import extract_attachments
from .cache import TTLCache
from .config import FamilyConfig
from .errors import IncompleteResultsError, SpondAssistantError, UpstreamError
from .models import FeedItem, PollSummary, PostSummary, PostThread
from .payload import Row, group_conflicts, group_id_of, text_value
from .payload import rows as read_rows
from .windows import parse_timestamp

POSTS_TTL = 300.0
LIMIT = 50
Kind = Literal["PLAIN", "POLL"]
_LABELS: dict[Kind, str] = {"PLAIN": "innlegg", "POLL": "avstemninger"}


def _voter(value: object) -> str:
    if isinstance(value, dict):
        data = cast(Row, value)
        for key in ("memberId", "id", "profileId"):
            if identifier := text_value(data.get(key)):
                return identifier
        return ""
    return text_value(value)


def _poll(data: Row, members: dict[str, str], now: datetime) -> PollSummary:
    deadline = parse_timestamp(data.get("dueBy"))
    options = read_rows(data.get("options") or [])
    result = PollSummary(
        options=[text_value(option.get("text")) for option in options],
        deadline=deadline,
        status="unknown",
    )
    if data.get("expired") is True or (deadline and deadline <= now):
        return result.model_copy(update={"status": "expired"})
    if (data.get("dueBy") and not deadline) or type(data.get("expired", False)) is not bool:
        return result
    behalf = data.get("behalfOfIds")
    if not isinstance(behalf, list) or not behalf:
        return result
    eligible = {text_value(m) for m in cast(list[object], behalf)}
    if "" in eligible:
        return result
    mine = eligible.intersection(members)
    if not mine:
        return result.model_copy(update={"status": "not_applicable"})
    # Hidden, missing or unrecognizable votes must never trigger a task.
    if not options or not text_value(data.get("question")) or not all(result.options):
        return result
    votes: set[str] = set()
    for batch in [data.get("blankVotes", []), *(o.get("votes") for o in options)]:
        if not isinstance(batch, list):
            return result
        votes.update(_voter(vote) for vote in cast(list[object], batch))
    if "" in votes:
        return result
    missing = sorted(members[m] for m in mine - votes)
    return result.model_copy(
        update={"pending": missing, "status": "pending" if missing else "answered"}
    )


def _thread(row: Row, kind: Kind, group: str, members: dict[str, str], now: datetime) -> PostThread:
    pid, gid = text_value(row.get("id")), group_id_of(row)
    timestamp = parse_timestamp(row.get("timestamp"))
    if not pid or not timestamp:
        raise UpstreamError("Innlegg mangler ID eller tidspunkt.")
    comments: list[FeedItem] = []
    stack: list[tuple[Row, str | None]] = [
        (c, None) for c in reversed(read_rows(row.get("comments") or []))
    ]
    while stack:
        child, parent = stack.pop()
        if group_conflicts(child, gid) or child.get("postId", pid) != pid:
            raise UpstreamError("En kommentar tilhørte et annet innlegg.")
        sent = parse_timestamp(child.get("timestamp"))
        text = text_value(child.get("text"))
        cid = (
            text_value(child.get("id"))
            or hashlib.sha256(json.dumps([pid, parent, str(sent), text]).encode()).hexdigest()
        )
        comments.append(
            FeedItem(
                kind="comment",
                id=cid,
                group_id=gid,
                group_name=group,
                timestamp=sent,
                post_id=pid,
                parent_id=parent,
                text=text,
                attachments=extract_attachments(child, "comment", gid, cid, post_id=pid),
            )
        )
        stack.extend((c, cid) for c in reversed(read_rows(child.get("children") or [])))
    fingerprint = sorted((c.id, c.parent_id or "", str(c.timestamp), c.text) for c in comments)
    title, body = text_value(row.get("title")), text_value(row.get("body"))
    poll = None
    if kind == "POLL":
        if not isinstance(row.get("poll"), dict):
            raise UpstreamError("Avstemningen mangler innhold.")
        data = cast(Row, row["poll"])
        if group_conflicts(data, gid):
            raise UpstreamError("Avstemningen tilhørte en annen gruppe.")
        poll = _poll(data, members, now)
        title = text_value(data.get("question")) or "Avstemning"
        body = text_value(data.get("description"))
    post = PostSummary(
        id=pid,
        group_id=gid,
        group_name=group,
        timestamp=timestamp,
        title=title,
        body=body,
        attachments=extract_attachments(row, "post", gid, pid),
        comment_attachment_ids=sorted(a.id for c in comments for a in c.attachments),
        kind="poll" if poll else "plain",
        poll=poll,
        comment_count=len(comments),
        comment_digest=hashlib.sha256(json.dumps(fingerprint).encode()).hexdigest(),
    )
    return PostThread(post=post, comments=comments)


@dataclass
class _Page:
    rows: list[Row]
    boundary: datetime | None


@dataclass
class WallSnapshot:
    threads: list[PostThread] = field(default_factory=list[PostThread])
    limits: dict[Kind, datetime] = field(default_factory=dict[Kind, datetime])
    failures: list[str] = field(default_factory=list[str])

    def warnings(self, since: datetime, *, open_polls: bool = False) -> list[str]:
        return self.failures + [
            f"Bare de {LIMIT} nyeste {_LABELS[kind]} på kontoen er kontrollert."
            for kind, boundary in self.limits.items()
            if boundary >= since or (open_polls and kind == "POLL")
        ]

    def recent(self, since: datetime) -> list[PostSummary]:
        if warnings := self.warnings(since):
            raise IncompleteResultsError(" ".join(warnings))
        return [t.post for t in self.threads if t.post.timestamp and t.post.timestamp >= since]


class Wall:
    def __init__(self, api: SafeSpondAPI, cache: TTLCache, family: FamilyConfig) -> None:
        self.api = api
        self.cache = cache
        self.groups = {group.id: group.label for group in family.groups.values()}
        self.members = {
            gid: {
                p.member_for(gid): alias for alias, p in family.people.items() if gid in p.group_ids
            }
            for gid in self.groups
        }

    async def _page(self, kind: Kind) -> _Page:
        async def fetch() -> _Page:
            raw = await self.api.call(
                "posts" if kind == "PLAIN" else "polls",
                lambda: self.api.client.get_wall_posts(kind=kind, limit=LIMIT),
            )
            rows = read_rows(raw)
            # The cap applies across ALL groups, including ones outside the family.
            boundary = None
            if len(rows) >= LIMIT:
                boundary = min(
                    parse_timestamp(r.get("timestamp")) or datetime.max.replace(tzinfo=UTC)
                    for r in rows
                )
            return _Page([r for r in rows if group_id_of(r) in self.groups], boundary)

        return await self.cache.get_or_load(f"posts:{kind}", POSTS_TTL, fetch, _Page)

    async def read(
        self,
        now: datetime,
        *,
        group_id: str | None = None,
        polls_only: bool = False,
        partial: bool = False,
    ) -> WallSnapshot:
        result = WallSnapshot()
        if not self.groups:
            return result
        seen: set[tuple[str, str]] = set()
        kinds: tuple[Kind, ...] = ("POLL",) if polls_only else ("PLAIN", "POLL")
        for kind in kinds:
            try:
                page = await self._page(kind)
                if page.boundary:
                    result.limits[kind] = page.boundary
            except SpondAssistantError as exc:
                if not partial:
                    raise
                result.failures.append(f"Kunne ikke hente {_LABELS[kind]}. {exc}")
                continue
            for row in page.rows:
                gid = group_id_of(row)
                if gid not in self.groups or (group_id is not None and gid != group_id):
                    continue
                try:
                    if row.get("type", kind) != kind or (kind == "PLAIN" and row.get("poll")):
                        raise UpstreamError("Uventet innleggstype fra Spond.")
                    thread = _thread(row, kind, self.groups[gid], self.members[gid], now)
                except UpstreamError as exc:
                    if not partial:
                        raise
                    if str(exc) not in result.failures:
                        result.failures.append(str(exc))
                    continue
                key = (gid, thread.post.id)
                if key not in seen:
                    result.threads.append(thread)
                    seen.add(key)
        result.threads.sort(key=lambda t: t.post.timestamp or now, reverse=True)
        return result
