"""Typed, deliberately concise service outputs."""

from datetime import UTC, date, datetime
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, PlainSerializer, model_validator

from .windows import OSLO


def _local_time(value: datetime) -> str:
    return value.astimezone(OSLO).isoformat()


LocalTime = Annotated[datetime, PlainSerializer(_local_time, when_used="json")]


class OutputModel(BaseModel):
    model_config = ConfigDict(frozen=True)


class Attachment(OutputModel):
    id: str
    name: str
    kind: Literal["pdf", "image", "video", "file"]
    url: str = Field(default="", exclude=True, repr=False)


class AttachmentResult(OutputModel):
    attachment: Attachment
    text: str | None = None
    page: int | None = None
    truncated: bool = False
    link: str | None = None
    warnings: list[str] = Field(default_factory=list[str])


class GroupSummary(OutputModel):
    id: str
    name: str
    member_count: int


class AttendanceSummary(OutputModel):
    person: str
    status: Literal["accepted", "declined", "unanswered", "waiting", "unknown"]


class EventSummary(OutputModel):
    id: str
    heading: str
    start: LocalTime | None = None
    end: LocalTime | None = None
    location: str | None = None
    cancelled: bool = False
    attendance: AttendanceSummary | None = None
    group_id: str | None = None
    group_name: str | None = None
    response_deadline: LocalTime | None = None
    meeting_time: LocalTime | None = None


class EventDetail(EventSummary):
    description: str | None = None
    address: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    accepted_count: int = 0
    declined_count: int = 0
    unanswered_count: int = 0


class PollSummary(OutputModel):
    options: list[str]
    deadline: LocalTime | None
    status: Literal["pending", "answered", "expired", "unknown", "not_applicable"]
    pending: list[str] = Field(default_factory=list[str])


class PostSummary(OutputModel):
    id: str
    group_id: str
    group_name: str
    timestamp: LocalTime | None = None
    title: str = ""
    body: str
    comment_count: int = 0
    comment_digest: str = Field(default="", exclude=True)
    comment_attachment_ids: list[str] = Field(default_factory=list[str], exclude=True)
    attachments: list[Attachment] = Field(default_factory=list[Attachment])
    kind: Literal["plain", "poll"] = "plain"
    poll: PollSummary | None = None


class FeedItem(OutputModel):
    kind: Literal["notification", "reminder", "chat", "message", "comment", "post", "poll"]
    id: str
    group_id: str
    group_name: str
    timestamp: LocalTime | None
    text: str
    subject: str | None = None
    event_id: str | None = None
    post_id: str | None = None
    parent_id: str | None = None
    chat_id: str | None = None
    unread: bool | None = None
    attachments: list[Attachment] = Field(default_factory=list[Attachment])


class FeedResult(OutputModel):
    items: list[FeedItem]
    warnings: list[str] = Field(default_factory=list[str])


class PostThread(OutputModel):
    post: PostSummary
    comments: list[FeedItem]


class PostReport(OutputModel):
    items: list[PostSummary]
    warnings: list[str] = Field(default_factory=list[str])


class ResponseNeeded(OutputModel):
    kind: Literal["invitation", "poll", "reminder"]
    id: str
    group_name: str | None
    heading: str
    person: str | None = None
    deadline: LocalTime | None = None
    start: LocalTime | None = None
    status: Literal["pending", "unknown"] = "pending"
    reminded: bool = False


class FamilyDigest(OutputModel):
    since: LocalTime
    needs_response: list[ResponseNeeded]
    items: list[FeedItem]
    warnings: list[str] = Field(default_factory=list[str])


class WriteResult(OutputModel):
    ok: bool
    operation: Literal["respond", "message"]
    status: str


class FamilyEvent(EventSummary):
    people: list[AttendanceSummary]
    description: str | None = None


class Deadline(OutputModel):
    event_id: str
    heading: str
    person: str
    start: LocalTime
    deadline: LocalTime | None
    status: Literal["open", "expired", "no_deadline"]


class BusyPeriod(OutputModel):
    heading: str = Field(default="Kalenderavtale", min_length=1, max_length=200)
    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.end.astimezone(UTC) <= self.start.astimezone(UTC):
            raise ValueError("End must be later than start.")
        return self


class ConflictSide(OutputModel):
    event_id: str | None
    heading: str
    people: list[str]


class Conflict(OutputModel):
    first: ConflictSide
    second: ConflictSide
    start: LocalTime
    end: LocalTime
    tentative: bool


class Change(OutputModel):
    kind: Literal[
        "new", "changed", "cancelled", "reinstated", "new_post", "updated_post", "response_reset"
    ]
    id: str
    person: str | None = None
    heading: str
    group_name: str | None = None
    start: LocalTime | None = None
    previous_start: LocalTime | None = None
    fields: list[str] = Field(default_factory=list)


class ChangeReport(OutputModel):
    status: Literal["baseline", "compared", "unavailable"]
    since: LocalTime | None = None
    items: list[Change] = Field(default_factory=list[Change])
    warnings: list[str] = Field(default_factory=list)


class Trip(OutputModel):
    event_id: str
    heading: str
    people: list[str]
    location: str | None
    arrival: LocalTime
    departure: LocalTime | None
    travel_minutes: int | None
    buffer_minutes: int
    tentative: bool
    coordination: list[str] = Field(default_factory=list[str])


class MorningReport(OutputModel):
    digest: FamilyDigest
    transport: list[Trip] = Field(default_factory=list[Trip])
    day: date
    timezone: str = "Europe/Oslo"
    today: list[FamilyEvent]
    deadlines: list[Deadline]
    conflicts: list[Conflict]
    changes: ChangeReport
    warnings: list[str]
