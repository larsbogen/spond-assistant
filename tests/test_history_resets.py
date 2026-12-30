"""Privacy, migration and response changes in each independent comparison view."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from spond_assistant.history import History
from spond_assistant.models import AttendanceSummary, FamilyEvent, PostSummary

NOW = datetime(2026, 12, 30, 8, tzinfo=UTC)
START = NOW + timedelta(days=3)
UNTIL = NOW + timedelta(days=30)


@pytest.fixture
def history(tmp_path, family):
    return History(tmp_path, "secret-account", family)


def event(*statuses, start=START, cancelled=False):
    return FamilyEvent(
        id="secret-event",
        heading="Hjemmekamp",
        start=start,
        group_name="Lag A",
        cancelled=cancelled,
        people=[AttendanceSummary(person=f"child-{i}", status=s) for i, s in enumerate(statuses)],
    )


def post(**overrides):
    fields = {
        "id": "secret-post",
        "group_id": "secret-group",
        "group_name": "Lag A",
        "timestamp": NOW - timedelta(hours=1),
        "title": "Privat tittel",
        "body": "Privat tekst",
        "comment_count": 1,
        "comment_digest": "first-comment",
    }
    return PostSummary(**(fields | overrides))


@pytest.mark.parametrize("view", ["morning", "changes"])
def test_reset_is_per_person_and_preserves_time_change(history, tmp_path, view):
    first = event("accepted", "declined", "waiting", "unanswered", "unknown", "accepted")
    history.compare(view, NOW, UNTIL, [first], [post()])
    on_disk = (tmp_path / f"{view}.json").read_text()
    for marker in (
        "secret-",
        "child-",
        "Privat",
        "first-comment",
        "accepted",
        "declined",
        "waiting",
    ):
        assert marker not in on_disk

    moved = event(*(["unanswered"] * 5), "unknown", start=START + timedelta(hours=1))
    changes = history.compare(view, NOW, UNTIL, [moved], [post()]).items
    assert [(c.kind, c.person) for c in changes] == [
        ("response_reset", "child-0"),
        ("response_reset", "child-1"),
        ("response_reset", "child-2"),
        ("changed", None),
    ]
    assert all(c.start == moved.start and c.id == moved.id for c in changes)
    assert changes[-1].fields == ["start"]
    assert changes[-1].previous_start == START
    assert history.compare(view, NOW, UNTIL, [moved], [post()]).items == []


def test_reset_can_occur_without_time_change(history):
    history.compare("changes", NOW, UNTIL, [event("accepted")], [])
    (reset,) = history.compare("changes", NOW, UNTIL, [event("unanswered")], []).items
    assert (reset.kind, reset.person) == ("response_reset", "child-0")


def test_cancellation_does_not_ask_for_new_response(history):
    history.compare("changes", NOW, UNTIL, [event("accepted")], [])
    (change,) = history.compare(
        "changes", NOW, UNTIL, [event("unanswered", cancelled=True)], []
    ).items
    assert change.kind == "cancelled"


def test_comments_and_title_tracked_even_if_body_is_unchanged(history):
    history.compare("morning", NOW, UNTIL, [], [post()])
    added = post(comment_count=2, comment_digest="new-reply")
    (change,) = history.compare("morning", NOW, UNTIL, [], [added]).items
    assert (change.kind, change.fields) == ("updated_post", ["comments"])
    edited = post(comment_count=2, comment_digest="edited-reply")
    (change,) = history.compare("morning", NOW, UNTIL, [], [edited]).items
    assert change.fields == ["comments"]
    titled = post(title="T" * 181, comment_count=2, comment_digest="edited-reply")
    (change,) = history.compare("morning", NOW, UNTIL, [], [titled]).items
    assert change.fields == ["heading"]
    assert len(change.heading) == 180 and change.heading.endswith("…")
    assert history.compare("morning", NOW, UNTIL, [], [titled]).items == []


def test_poll_deadline_and_options_are_tracked_without_vote_history(history, tmp_path):
    poll = {
        "deadline": START,
        "options": ["Kiosk", "Baking"],
        "status": "pending",
        "pending": ["child-0"],
    }
    history.compare("morning", NOW, UNTIL, [], [post(kind="poll", poll=poll)])
    snapshot = (tmp_path / "morning.json").read_text()
    assert all(s not in snapshot for s in ("Kiosk", "child-0", "pending"))
    poll.update(status="answered", pending=[])
    assert not history.compare("morning", NOW, UNTIL, [], [post(kind="poll", poll=poll)]).items
    poll.update(options=["Kiosk", "Baking", "Rydding"], deadline=START + timedelta(hours=1))
    (change,) = history.compare("morning", NOW, UNTIL, [], [post(kind="poll", poll=poll)]).items
    assert change.fields == ["options", "response_deadline"]


def test_legacy_snapshot_retains_comparisons_without_inventing_changes(history, tmp_path):
    history.compare("changes", NOW, UNTIL, [event("accepted")], [post()])
    path = tmp_path / "changes.json"
    snapshot = json.loads(path.read_text())
    del snapshot["version"]
    for record in snapshot["events"].values():
        del record["answered"]
    snapshot["posts"] = {key: value["body"] for key, value in snapshot["posts"].items()}
    path.write_text(json.dumps(snapshot))

    old_poll = post(id="old", kind="poll")
    new_poll = post(id="new", kind="poll", timestamp=NOW + timedelta(minutes=1))
    later = NOW + timedelta(hours=1)
    observed = event("unanswered", start=START + timedelta(minutes=30))
    posts = [post(), old_poll, new_poll]
    report = history.compare("changes", later, UNTIL, [observed], posts)
    assert report.status == "compared"
    assert [(c.kind, c.id) for c in report.items] == [
        ("changed", "secret-event"),
        ("new_post", "new"),
    ]
    assert history.compare("changes", later, UNTIL, [observed], posts).items == []
