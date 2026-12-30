from datetime import UTC, datetime, timedelta

import pytest

from conftest import GROUP_ID, MEMBER_ID
from spond_assistant.config import FamilyConfig
from spond_assistant.errors import IncompleteResultsError, UpstreamError
from spond_assistant.models import BusyPeriod
from spond_assistant.service import SpondService

NOW = datetime(2026, 1, 9, 6, tzinfo=UTC)


def row(key, hour, **kw):
    start = NOW.replace(hour=hour)
    return {
        "id": key,
        "heading": f"Private title {key}",
        "startTimestamp": start.isoformat(),
        "endTimestamp": (start + timedelta(hours=2)).isoformat(),
        "responses": {"acceptedIds": [MEMBER_ID], "unansweredIds": ["other"]},
        "description": "Private instructions",
        "location": {"feature": "Private place"},
        **kw,
    }


@pytest.fixture
def shared(service, family, tmp_path, client):
    data = family.model_dump()
    data["people"]["sibling"] = {"member_id": "other", "group_ids": [GROUP_ID]}
    client.wall_pages["PLAIN"] = [
        {
            "id": "private-post",
            "groupId": GROUP_ID,
            "timestamp": NOW.isoformat(),
            "body": "Private post text",
        }
    ]
    client.get_events.return_value = [row("late", 17), row("early", 16)]
    return SpondService(
        service.api,
        FamilyConfig.model_validate(data),
        clock=lambda: NOW,
        state_dir=tmp_path,
        account="private-account",
    )


async def test_single_family_read_and_deduplication(shared, client):
    client.get_events.return_value.append(row("early", 16))
    result = await shared.family_events()
    assert [e.id for e in result] == ["early", "late"]
    assert [(p.person, p.status) for p in result[0].people] == [
        ("child-a", "accepted"),
        ("sibling", "unanswered"),
    ]
    client.get_events.assert_awaited_once()
    assert (await shared.conflicts())[0].tentative is False
    assert len(await shared.conflicts()) == 1


async def test_deadlines_are_actionable_then_missing_then_expired(shared, client):
    client.get_events.return_value = [
        row("none", 16),
        row("urgent", 17, rsvpDate="2026-01-09T08:00:00Z"),
        row("later", 12, rsvpDate="2026-01-09T09:00:00Z"),
        row("expired", 15, rsvpDate=NOW.isoformat()),
        row("off", 10, cancelled=True),
        row("unknown", 14, responses={}),
        row("waiting", 14, responses={"waitinglistIds": ["other"]}),
        row("invalid", 14, responses={"declinedIds": ["other"], "unansweredIds": ["other"]}),
    ]
    assert [(d.event_id, d.status) for d in await shared.deadlines()] == [
        ("urgent", "open"),
        ("later", "open"),
        ("none", "no_deadline"),
        ("expired", "expired"),
    ]
    assert await shared.deadlines(person="CHILD-A") == []
    assert [e.id for e in await shared.unanswered("sibling", 30)] == ["urgent", "later", "none"]
    assert [e.id for e in await shared.attendance(person=None, days=30)] == [
        "later",
        "none",
        "urgent",
    ]


async def test_response_freshness_and_aging_even_on_cache_hit(shared, client, monkeypatch):
    clock = 123.0
    monkeypatch.setattr(
        "spond_assistant.cache.time", type("Clock", (), {"monotonic": lambda: clock})
    )
    client.get_events.return_value = [
        row("x", 16, rsvpDate=(NOW + timedelta(seconds=5)).isoformat())
    ]
    assert len(await shared.unanswered("sibling", 7)) == 1
    shared.clock = lambda: NOW + timedelta(seconds=5)
    assert await shared.unanswered("sibling", 7) == []
    assert client.get_events.await_count == 1
    client.get_events.return_value = [row("x", 16, responses={"acceptedIds": ["other"]})]
    clock += 121
    assert (await shared.events("sibling", 7))[0].attendance.status == "accepted"
    assert client.get_events.await_count == 2


async def test_conflicts_exclude_cancelled_declined_unknown_and_touching(shared, client):
    client.get_events.return_value = [
        row("x", 9),
        row("y", 11),
        row("z", 10, cancelled=True),
        row("out", 10, responses={"declinedIds": [MEMBER_ID]}),
        row("unknown", 10, responses={}),
        row("wait", 10, responses={"waitinglistIds": ["other"]}),
    ]
    assert await shared.conflicts() == []
    busy = [BusyPeriod(start="2026-01-09T11:30:00+01:00", end="2026-01-09T12:00:00+01:00")]
    result = await shared.conflicts(busy=busy)
    assert len(result) == 1
    assert result[0].first.event_id == "x"
    assert result[0].second.event_id is None
    assert result[0].end - result[0].start == timedelta(minutes=30)


async def test_tentative_overlap_uses_meeting_time(shared, client):
    client.get_events.return_value = [
        row("x", 9),
        row(
            "y", 11, meetupTimestamp="2026-01-09T10:45:00Z", responses={"unansweredIds": ["other"]}
        ),
    ]
    (conflict,) = await shared.conflicts()
    assert conflict.tentative
    assert conflict.end - conflict.start == timedelta(minutes=15)


async def test_morning_today_in_oslo_includes_ongoing_and_excludes_finished(shared, client):
    client.get_events.return_value = [
        row("done", 4),
        row("active", 5),
        row("later", 22),
        row("tomorrow", 23, rsvpDate="2026-01-09T22:59:59Z"),
        row("next", 23, rsvpDate="2026-01-09T23:00:00Z"),
    ]
    report = await shared.morning()
    assert [e.id for e in report.today] == ["active", "later"]
    assert [d.event_id for d in report.deadlines] == ["tomorrow", "later"]
    assert report.model_dump(mode="json")["today"][1]["start"] == "2026-01-09T23:00:00+01:00"
    assert report.changes.status == "baseline"


async def test_changes_are_private_persistent_and_morning_is_independent(shared, client, tmp_path):
    assert (await shared.morning()).changes.status == "baseline"
    assert (await shared.changes()).status == "baseline"
    for path in tmp_path.iterdir():
        assert path.stat().st_mode & 0o777 == 0o600
        for value in ("early", "late", "Private", "private", "sibling", GROUP_ID, MEMBER_ID):
            assert value not in path.read_text()
    client.get_events.return_value = [
        row("early", 15, location={"feature": "New field"}, meetupTimestamp="2026-01-09T14:45:00Z"),
        row("late", 17, cancelled=True),
        row("new", 18),
    ]
    client.wall_pages["PLAIN"][0]["body"] = "Updated"
    client.wall_pages["PLAIN"].append(
        {"id": "new", "groupId": GROUP_ID, "timestamp": NOW.isoformat(), "body": "New"}
    )
    other = SpondService(
        shared.api,
        shared.family,
        state_dir=tmp_path,
        account="private-account",
        clock=lambda: NOW + timedelta(minutes=30),
    )
    changed = await other.changes()
    assert changed.status == "compared"
    assert [item.kind for item in changed.items] == [
        "changed",
        "cancelled",
        "new",
        "updated_post",
        "new_post",
    ]
    assert set(changed.items[0].fields) == {"start", "end", "location", "meeting_time"}
    assert changed.items[0].previous_start == NOW.replace(hour=16)
    assert (await other.changes()).items == []
    assert (await other.morning()).changes.items == changed.items


async def test_missing_events_are_not_reported_as_cancelled(shared, client):
    await shared.changes()
    client.get_events.return_value = []
    shared.cache.clear()
    assert (await shared.changes()).items == []


async def test_partial_failure_preserves_history(shared, client, tmp_path):
    await shared.morning()
    path = tmp_path / "morning.json"
    previous = path.read_bytes()
    shared.cache.clear()
    client.get_events.return_value = [row("early", 12)]
    client.get_wall_posts.side_effect = ValueError("secret details")
    report = await shared.morning()
    assert report.today and report.changes.status == "unavailable"
    assert "secret details" not in str(report)
    assert path.read_bytes() == previous
    shared.cache.clear()
    client.get_events.side_effect = ValueError("secret details")
    with pytest.raises(UpstreamError):
        await shared.morning()
    assert path.read_bytes() == previous


async def test_baseline_expires_or_resets_for_other_family(shared, tmp_path):
    await shared.changes()
    shared.clock = lambda: NOW + timedelta(days=7)
    assert (await shared.changes()).status == "baseline"
    other = SpondService(
        shared.api, shared.family, state_dir=tmp_path, account="other", clock=shared.clock
    )
    assert (await other.changes()).status == "baseline"
    (tmp_path / "changes.json").write_text("broken")
    assert (await other.changes()).status == "baseline"


async def test_unavailable_storage_is_reported(shared, tmp_path):
    bad = tmp_path / "file"
    bad.write_text("keep")
    shared.history.directory = bad
    report = await shared.morning()
    assert report.today and report.changes.status == "unavailable"
    assert bad.read_text() == "keep"


@pytest.mark.parametrize("field", ["rsvpDate", "startTimestamp"])
async def test_invalid_dates_do_not_advance_baseline(shared, client, field, tmp_path):
    client.get_events.return_value = [row("x", 10, **{field: "bad date"})]
    with pytest.raises(IncompleteResultsError):
        await shared.changes()
    assert not (tmp_path / "changes.json").exists()


async def test_text_briefing_has_norwegian_times_and_no_ids(shared, client):
    from spond_assistant.briefing import render_morning

    client.get_events.return_value = [
        row("x", 9, meetupTimestamp="2026-01-09T08:45:00Z", rsvpDate="2026-01-09T07:00:00Z"),
        row("y", 10),
        row("z", 11, cancelled=True),
    ]
    first = render_morning(await shared.morning())
    for phrase in (
        "10.00\N{EN DASH}12.00",
        "Oppmøte 09.45",
        "Nytt grunnlag",
        "AVLYST",
        "Svar innen",
        "Kollisjoner",
    ):
        assert phrase in first
    assert MEMBER_ID not in first and GROUP_ID not in first
    client.get_events.return_value[0] = row("x", 8)
    shared.cache.clear()
    second = render_morning(await shared.morning())
    assert "10.00 → 09.01. kl. 09.00" in second
