"""Reviewable suggestions. Only an explicitly selected title and due time leave this process."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import NAMESPACE_URL, uuid5

import httpx
from pydantic import BaseModel, Field, ValidationError

from .errors import ConfigurationError, UnconfirmedWriteError
from .models import Deadline, LocalTime, OutputModel, PostSummary
from .windows import OSLO

_ACTION = re.compile(
    r"\b(dugnad\w*|kioskvakt\w*|vaktliste\w*|påmelding\w*|meld (?:deg|dere) på|"
    r"frist\w*|gi beskjed|husk|ta med|felleskjøring|samkjøring|svar innen|må svare)\b",
    re.I,
)


class Suggestion(OutputModel):
    key: str
    source: Literal["rsvp", "post"]
    content: str
    due: LocalTime | None
    project_id: str | None
    preview: str | None = None


class TaskReceipt(OutputModel):
    task_id: str
    status: Literal["confirmed"] = "confirmed"


class _SyncReply(BaseModel):
    sync_status: dict[str, str | dict[str, Any]]
    temp_id_mapping: dict[str, str] = Field(default_factory=dict)


def _key(*fields: object) -> str:
    return str(uuid5(NAMESPACE_URL, json.dumps(["spond-assistant", *fields], default=str)))


def suggest(
    deadlines: list[Deadline],
    posts: list[PostSummary],
    project: str | None,
) -> list[Suggestion]:
    result: list[Suggestion] = []
    for item in deadlines:
        if item.status == "expired":
            continue
        starts = item.start.astimezone(OSLO).strftime("%d.%m. kl. %H.%M")
        title = " ".join(f"Svar i Spond · {item.person} · {starts} · {item.heading}".split())[:300]
        # Bind the preview to the deadline, start, target and displayed content.
        result.append(
            Suggestion(
                key=_key(
                    "rsvp", project, item.event_id, item.person, title, item.deadline, item.start
                ),
                source="rsvp",
                content=title,
                due=item.deadline,
                project_id=project,
            )
        )
    for post in sorted(
        posts, key=lambda p: p.timestamp or datetime.min.replace(tzinfo=UTC), reverse=True
    ):
        if not post.timestamp or not _ACTION.search(post.body):
            continue
        action = "Følg opp dugnad" if "dugnad" in post.body.casefold() else "Følg opp beskjed"
        posted = post.timestamp.astimezone(OSLO).strftime("%d.%m. kl. %H.%M")
        title = f"{action} i Spond · {' '.join(post.group_name.split())} · innlegg {posted}"[:300]
        result.append(
            Suggestion(
                key=_key("post", project, post.group_id, post.id, title, post.body),
                source="post",
                content=title,
                preview=" ".join(post.body.split())[:240],
                due=None,
                project_id=project,
            )
        )
    return list({item.key: item for item in result}.values())


async def create(suggestion: Suggestion, token: str) -> TaskReceipt:
    if not token:
        raise ConfigurationError("TODOIST_API_TOKEN mangler.")
    args: dict[str, Any] = {"content": suggestion.content}
    if suggestion.project_id:
        args["project_id"] = suggestion.project_id
    if suggestion.due:
        args["due"] = {
            "date": suggestion.due.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "timezone": "Europe/Oslo",
        }
    temp = _key("temporary", suggestion.key)
    command = {"type": "item_add", "temp_id": temp, "uuid": suggestion.key, "args": args}
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
            response = await client.post(
                "https://api.todoist.com/api/v1/sync",
                headers={"Authorization": f"Bearer {token}"},
                data={"commands": json.dumps([command])},
            )
        if response.status_code in (401, 403):
            raise ConfigurationError("Todoist avviste tilgangen. Kontroller token og prosjekt.")
        response.raise_for_status()
        result = _SyncReply.model_validate_json(response.content)
        task_id = result.temp_id_mapping.get(temp)
        if result.sync_status.get(suggestion.key) == "ok" and task_id and task_id.strip():
            return TaskReceipt(task_id=task_id)
    except (httpx.HTTPError, ValidationError, UnicodeError):
        pass
    raise UnconfirmedWriteError("Oppgaven ble ikke bekreftet. Sjekk Todoist før du prøver igjen.")
