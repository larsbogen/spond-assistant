"""Typed, deliberately concise service outputs."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class OutputModel(BaseModel):
    model_config = ConfigDict(frozen=True)


class GroupSummary(OutputModel):
    id: str
    name: str
    member_count: int


class AttendanceSummary(OutputModel):
    person: str
    status: Literal["accepted", "declined", "unanswered", "unknown"]


class EventSummary(OutputModel):
    id: str
    heading: str
    start: datetime | None = None
    end: datetime | None = None
    location: str | None = None
    cancelled: bool = False
    attendance: AttendanceSummary | None = None


class EventDetail(EventSummary):
    description: str | None = None
    address: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    response_deadline: datetime | None = None
    accepted_count: int = 0
    declined_count: int = 0
    unanswered_count: int = 0


class PostSummary(OutputModel):
    id: str
    group_id: str
    group_name: str
    timestamp: datetime | None = None
    body: str
    comment_count: int = 0


class WriteResult(OutputModel):
    ok: bool
    operation: Literal["respond", "message"]
    status: str
