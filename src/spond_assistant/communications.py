"""Read-only notifications and verified group conversations for configured teams."""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime
from typing import cast

from .api import SafeSpondAPI
from .attachments import extract_attachments
from .cache import TTLCache
from .config import FamilyConfig
from .errors import (
    AuthenticationError,
    NotFoundError,
    RateLimitedError,
    SpondAssistantError,
)
from .models import FeedItem, FeedResult
from .payload import Row, group_conflicts, group_id_of, nested_row, text_value
from .payload import rows as read_rows
from .windows import parse_timestamp

ACTIVITY_LIMIT = 100
CHAT_LIMIT = 20
MESSAGE_LIMIT = 10
RECENT_CHAT_LIMIT = 5
CHAT_TTL = 60.0
_ACTIVITIES = {
    "new_post": "Nytt innlegg",
    "comment": "Ny kommentar",
    "post_comment": "Ny kommentar",
    "chat_mention": "Nevnt i gruppechat",
    "schedule_event": "Ny aktivitet",
    "update_event": "Endret aktivitet",
    "cancel_event": "Avlyst aktivitet",
    "update_spond_comment": "Kommentar på aktivitet",
    "invite_event": "Invitert til aktivitet",
    "nag": "Purring på svar",
}
_CHATS = {"GROUP": "Gruppechat", "CLUB_MESSAGE": "Klubbmelding"}


def _message_number(row: Row) -> int:
    number = row.get("msgNum")
    return number if type(number) is int and number > 0 else 0


def _time(item: FeedItem) -> datetime:
    return item.timestamp or datetime.min.replace(tzinfo=UTC)


def _feed(items: list[FeedItem], warnings: list[str], *, newest_first: bool = True) -> FeedResult:
    return FeedResult(
        items=sorted(items, key=_time, reverse=newest_first), warnings=list(dict.fromkeys(warnings))
    )


class Communications:
    def __init__(self, api: SafeSpondAPI, cache: TTLCache, family: FamilyConfig) -> None:
        self.api = api
        self.cache = cache
        self.family = family
        self.labels = {g.id: g.label for g in family.groups.values() if g.id.strip()}

    async def updates(self, since: datetime, group: str | None = None) -> FeedResult:
        selected = self.family.group(group).id if group is not None else None
        if not self.labels:
            return FeedResult(items=[])
        rows = read_rows(
            await self.api.call(
                "activities", lambda: self.api.client.get_activities(limit=ACTIVITY_LIMIT)
            )
        )
        warnings: list[str] = []
        chats: dict[str, str] | None = None
        seen: dict[tuple[str, ...], FeedItem] = {}
        counts: Counter[tuple[str, ...]] = Counter()
        reached_cutoff = False
        for row in rows[:ACTIVITY_LIMIT]:
            timestamp = parse_timestamp(row.get("timestamp"))
            if timestamp and timestamp < since:
                reached_cutoff = True
                continue
            gid = group_id_of(row)
            if gid not in self.labels or (selected is not None and gid != selected):
                continue
            kind = text_value(row.get("type"))
            if kind not in _ACTIVITIES:
                continue
            if not timestamp:
                warnings.append("Varsler uten gyldig tidspunkt er utelatt.")
                continue
            event = nested_row(row.get("spond"))
            comment = nested_row(row.get("comment"))
            post = nested_row(row.get("post"))
            chat = nested_row(row.get("chat"))
            if any(group_conflicts(part, gid) for part in (event, comment, post, chat)):
                warnings.append("Varsler med motstridende grupper er utelatt.")
                continue
            event_id = text_value(event.get("id"))
            post_id = text_value(post.get("id"))
            chat_id = text_value(chat.get("id"))
            if kind == "chat_mention" or row.get("chat") is not None:
                if not chat_id or ("type" in chat and text_value(chat.get("type")) not in _CHATS):
                    continue
                if chats is None:
                    try:
                        index = await self.chats(group)
                        warnings.extend(index.warnings)
                        chats = {item.id: item.group_id for item in index.items}
                    except AuthenticationError:
                        raise
                    except SpondAssistantError:
                        warnings.append(
                            "Kunne ikke kontrollere gruppechatter. Chatvarsler er utelatt."
                        )
                        chats = {}
                if chats.get(chat_id) != gid:
                    continue
            is_comment = bool(post_id and kind in ("comment", "post_comment"))
            comment_id = text_value(comment.get("id"))
            body = text_value(comment.get("text"))
            target = post_id or event_id or chat_id
            identifier = text_value(row.get("id")) or f"{kind}:{target}:{timestamp.isoformat()}"
            # Collapse repeated notifications, but keep different replies on one post.
            key = (
                gid,
                kind,
                target or identifier,
                text_value(nested_row(row.get("user")).get("id")),
                comment_id or body,
            )
            counts[key] += 1
            if key in seen and _time(seen[key]) >= timestamp:
                continue
            details = [_ACTIVITIES[kind], text_value(event.get("heading")), body]
            seen[key] = FeedItem(
                kind="reminder" if kind == "nag" else "comment" if is_comment else "notification",
                id=comment_id if is_comment and comment_id else identifier,
                group_id=gid,
                group_name=self.labels[gid],
                timestamp=timestamp,
                text=": ".join(filter(None, details)),
                event_id=event_id or None,
                post_id=post_id or None,
                parent_id=(text_value(comment.get("parentId")) or None) if is_comment else None,
                chat_id=chat_id or None,
            )
        if len(rows) >= ACTIVITY_LIMIT and not reached_cutoff:
            warnings.append(f"Bare de {ACTIVITY_LIMIT} nyeste varslene er kontrollert.")
        items = [
            item.model_copy(update={"text": f"{item.text} ({counts[key]} varsler)"})
            if counts[key] > 1
            else item
            for key, item in seen.items()
        ]
        return _feed(items, warnings)

    async def chats(self, group: str | None = None) -> FeedResult:
        selected = self.family.group(group).id if group is not None else None
        if not self.labels:
            return FeedResult(items=[])
        # Never cache the account-wide response, participants or private message previews.
        result = await self.cache.get_or_load("chats", CHAT_TTL, self._chat_index, FeedResult)
        return FeedResult(
            items=[
                item
                for item in result.items
                if item.group_id in self.labels and (selected is None or item.group_id == selected)
            ],
            warnings=result.warnings,
        )

    async def _chat_index(self) -> FeedResult:
        rows = read_rows(
            await self.api.call("chats", lambda: self.api.client.get_chats(limit=CHAT_LIMIT))
        )
        counts = Counter(text_value(row.get("id")) for row in rows)
        items: list[FeedItem] = []
        warnings: list[str] = []
        if len(rows) >= CHAT_LIMIT:
            warnings.append(f"Bare de {CHAT_LIMIT} nyeste samtalene er kontrollert.")
        for row in rows[:CHAT_LIMIT]:
            gid = group_id_of(row)
            kind = text_value(row.get("type"))
            if kind in _CHATS and not gid:
                warnings.append("Gruppechatter uten bekreftet gruppe-ID er utelatt.")
            if gid not in self.labels or kind not in _CHATS:
                continue
            participants = row.get("participants")
            if isinstance(participants, list) and 0 < len(cast(list[object], participants)) <= 2:
                continue
            chat_id = text_value(row.get("id"))
            if (
                row.get("id") != chat_id
                or counts[chat_id] != 1
                or not re.fullmatch(r"[a-zA-Z0-9_-]+", chat_id)
            ):
                warnings.append("En gruppechat med ugyldig eller tvetydig ID er utelatt.")
                continue
            unread = row.get("unread")
            newest = parse_timestamp(row.get("newestTimestamp")) or parse_timestamp(
                nested_row(row.get("message")).get("timestamp")
            )
            items.append(
                FeedItem(
                    kind="chat",
                    id=chat_id,
                    chat_id=chat_id,
                    group_id=gid,
                    group_name=self.labels[gid],
                    text=text_value(row.get("name")) or _CHATS[kind],
                    timestamp=newest,
                    unread=unread if isinstance(unread, bool) else None,
                )
            )
        return _feed(items, warnings)

    async def messages(self, chat_id: str, since: datetime | None = None) -> FeedResult:
        index = await self.chats()
        for chat in index.items:
            if chat.id == chat_id:
                return await self._history(chat, since)
        raise NotFoundError(
            f"Fant ikke en bekreftet gruppechat blant de {CHAT_LIMIT} nyeste samtalene."
        )

    async def _history(self, chat: FeedItem, since: datetime | None) -> FeedResult:
        rows = read_rows(
            await self.api.call(
                "chat_messages",
                lambda: self.api.client.get_chat_messages(chat_id=chat.id, limit=MESSAGE_LIMIT),
            )
        )
        items: list[FeedItem] = []
        warnings: list[str] = []
        numbers: list[int] = []
        reached_cutoff = False
        # Spond can return multiple messages with the same timestamp, newest first.
        for row in sorted(rows[:MESSAGE_LIMIT], key=_message_number):
            if (
                row.get("chatId", chat.id) != chat.id
                or group_conflicts(row, chat.group_id)
                or ("chatType" in row and text_value(row.get("chatType")) not in _CHATS)
                or row.get("type") == "DM"
            ):
                warnings.append("Meldinger med feil samtale eller gruppe er utelatt.")
                continue
            timestamp = parse_timestamp(row.get("timestamp"))
            if not timestamp:
                warnings.append("Meldinger uten gyldig tidspunkt er utelatt.")
                continue
            if since is not None and timestamp < since:
                reached_cutoff = True
                continue
            if number := _message_number(row):
                numbers.append(number)
                identifier = f"{chat.id}:{number}"
            else:
                identifier = text_value(row.get("id")) or f"{chat.id}:{timestamp.isoformat()}"
            items.append(
                FeedItem(
                    kind="message",
                    subject=chat.text if chat.text not in _CHATS.values() else None,
                    id=identifier,
                    chat_id=chat.id,
                    group_id=chat.group_id,
                    group_name=chat.group_name,
                    text=text_value(row.get("text")) or "(Melding uten tekst)",
                    attachments=extract_attachments(
                        row, "chat", chat.group_id, identifier, chat_id=chat.id
                    ),
                    timestamp=timestamp,
                )
            )
        if not reached_cutoff and (len(rows) >= MESSAGE_LIMIT or (numbers and min(numbers) > 1)):
            warnings.append(
                f"Eldre meldinger kan finnes. Spond viser høyst {MESSAGE_LIMIT} per chat."
            )
        return _feed(items, warnings, newest_first=False)

    async def recent_messages(self, since: datetime, group: str | None = None) -> FeedResult:
        index = await self.chats(group)
        active = [chat for chat in index.items if chat.timestamp is None or chat.timestamp >= since]
        warnings = list(index.warnings)
        items: list[FeedItem] = []
        if len(active) > RECENT_CHAT_LIMIT:
            warnings.append(f"Bare de {RECENT_CHAT_LIMIT} nyeste gruppechattene er kontrollert.")
        for chat in active[:RECENT_CHAT_LIMIT]:
            try:
                result = await self._history(chat, since)
            except AuthenticationError:
                raise
            except RateLimitedError:
                warnings.append("Spond begrenset antall oppslag. Meldingslisten er ufullstendig.")
                break
            except SpondAssistantError:
                warnings.append("Kunne ikke hente meldinger fra alle gruppechatter.")
                continue
            items.extend(result.items)
            warnings.extend(result.warnings)
        return _feed(items, warnings)
