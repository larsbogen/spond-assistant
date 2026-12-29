"""One private, replaceable baseline per view, without names, text or raw IDs."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel

from .config import FamilyConfig
from .models import Change, ChangeReport, FamilyEvent, PostSummary

RETENTION = timedelta(days=7)
View = Literal["changes", "morning"]


def _digest(value: object) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(data.encode()).hexdigest()


class _Record(BaseModel):
    start: AwareDatetime
    cancelled: bool
    fields: dict[str, str]


class _Snapshot(BaseModel):
    scope: str
    at: AwareDatetime
    until: AwareDatetime
    events: dict[str, _Record]
    posts: dict[str, str]


def _record(event: FamilyEvent) -> _Record:
    assert event.start is not None
    return _Record(
        start=event.start,
        cancelled=event.cancelled,
        fields={
            name: _digest(getattr(event, name))
            for name in (
                "heading",
                "end",
                "meeting_time",
                "location",
                "description",
                "response_deadline",
            )
        },
    )


def _compare(
    old: _Snapshot,
    current: _Snapshot,
    events: list[FamilyEvent],
    posts: list[PostSummary],
) -> list[Change]:
    items: list[Change] = []
    for event in events:
        key = _digest(event.id)
        record = current.events[key]
        previous = old.events.get(key)
        fields: list[str] = []
        kind: Literal["new", "changed", "cancelled", "reinstated"]
        if previous is None:
            # A new day entering the rolling window isn't itself a change.
            if record.start >= old.until:
                continue
            kind = "cancelled" if record.cancelled else "new"
        else:
            if previous.start != record.start:
                fields.append("start")
            fields.extend(k for k, v in record.fields.items() if previous.fields.get(k) != v)
            if previous.cancelled != record.cancelled:
                kind = "cancelled" if event.cancelled else "reinstated"
            elif fields:
                kind = "changed"
            else:
                continue
        items.append(
            Change(
                id=event.id,
                heading=event.heading,
                group_name=event.group_name,
                kind=kind,
                fields=fields,
                start=event.start,
                previous_start=previous.start if previous and "start" in fields else None,
            )
        )
    for post in posts:
        key = _digest((post.group_id, post.id))
        if old.posts.get(key) == current.posts[key]:
            continue
        items.append(
            Change(
                id=post.id,
                heading=post.body[:180],
                group_name=post.group_name,
                kind="updated_post" if key in old.posts else "new_post",
                start=post.timestamp,
            )
        )
    return items


class History:
    def __init__(self, directory: Path | None, account: str, family: FamilyConfig) -> None:
        self.directory = directory
        self.scope = _digest((account, family.model_dump(exclude={"transport"})))

    def compare(
        self,
        view: View,
        now: datetime,
        until: datetime,
        events: list[FamilyEvent],
        posts: list[PostSummary],
    ) -> ChangeReport:
        if self.directory is None:
            return ChangeReport(
                status="unavailable", warnings=["Lokal historikk er ikke satt opp."]
            )
        current = _Snapshot(
            scope=self.scope,
            at=now,
            until=until,
            events={_digest(e.id): _record(e) for e in events if e.start is not None},
            posts={_digest((p.group_id, p.id)): _digest(p.body) for p in posts},
        )
        path = self.directory / f"{view}.json"
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            old = self._read(path)
            if old and old.scope == self.scope and old.at > now:
                return ChangeReport(status="unavailable", warnings=["Et nyere grunnlag finnes."])
            if old and old.scope == self.scope and now - old.at < RETENTION:
                report = ChangeReport(
                    status="compared", since=old.at, items=_compare(old, current, events, posts)
                )
            else:
                report = ChangeReport(status="baseline")
            self._write(path, current)
            return report
        except OSError:
            return ChangeReport(
                status="unavailable", warnings=["Kunne ikke lese eller lagre lokal historikk."]
            )

    @staticmethod
    def _read(path: Path) -> _Snapshot | None:
        try:
            return _Snapshot.model_validate_json(path.read_bytes())
        except (FileNotFoundError, ValueError):
            return None

    @staticmethod
    def _write(path: Path, snapshot: _Snapshot) -> None:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            try:
                stream.write(snapshot.model_dump_json().encode())
                stream.close()
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
