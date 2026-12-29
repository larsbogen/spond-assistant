import json
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from conftest import EVENT_ID, MEMBER_ID
from spond_assistant import cli
from spond_assistant.calendar import apple_busy
from spond_assistant.config import FamilyConfig, TransportConfig
from spond_assistant.errors import ConfigurationError
from spond_assistant.models import BusyPeriod
from spond_assistant.service import SpondService
from spond_assistant.windows import Window

NOW = datetime(2027, 1, 5, 8, tzinfo=UTC)


@pytest.fixture
def travel(service, client, raw_event, tmp_path):
    family = FamilyConfig.model_validate(
        {
            **service.family.model_dump(),
            "transport": {
                "default_minutes": 20,
                "buffer_minutes": 5,
                "venues": {"sports FIELD": 15},
            },
        }
    )
    raw_event.update(
        startTimestamp="2027-01-05T16:00:00+01:00",
        endTimestamp="2027-01-05T17:30:00+01:00",
        meetupTimestamp="2027-01-05T15:45:00+01:00",
        rsvpDate="2027-01-05T14:00:00+01:00",
        responses={"acceptedIds": [MEMBER_ID]},
    )
    second = {
        **raw_event,
        "id": "e2",
        "heading": "Second",
        "startTimestamp": "2027-01-05T17:45:00+01:00",
        "endTimestamp": "2027-01-05T18:45:00+01:00",
        "meetupTimestamp": None,
        "responses": {"unansweredIds": [MEMBER_ID]},
        "location": {"feature": "Other"},
    }
    client.get_events.return_value = [
        raw_event,
        second,
        {**raw_event, "id": "cancel", "cancelled": True},
        {**raw_event, "id": "out", "responses": {"declinedIds": [MEMBER_ID]}},
        {**raw_event, "id": "unknown", "responses": {}},
    ]
    return SpondService(service.api, family, clock=lambda: NOW, state_dir=tmp_path)


async def test_departure_uses_meeting_venue_margin_and_detects_driver_overlap(travel):
    busy = BusyPeriod(start="2027-01-05T15:15:00+01:00", end="2027-01-05T15:30:00+01:00")
    first, second = await travel.travel(busy=[busy])
    assert first.model_dump(mode="json")["departure"] == "2027-01-05T15:25:00+01:00"
    assert first.arrival - first.departure == timedelta(minutes=20)
    assert second.travel_minutes == 20 and second.tentative
    assert sorted(first.coordination) == ["Kalenderavtale", "Second"]
    assert second.coordination == ["Practice"]
    assert not (await travel.conflicts())
    assert (await travel.morning([busy])).transport == [first, second]


async def test_transport_touching_boundaries_and_overrides(travel, client):
    first, second = await travel.travel(minutes=15, buffer=0)
    assert not first.coordination and not second.coordination
    client.get_events.return_value[1]["location"] = {"feature": "Sports field"}
    travel.cache.clear()
    assert not (await travel.travel(minutes=60))[0].coordination


async def test_no_estimate_never_implies_zero(service):
    (trip,) = await service.travel()
    assert trip.departure is None and trip.travel_minutes is None
    with pytest.raises(ConfigurationError):
        await service.travel(minutes=-1)


@pytest.mark.parametrize(
    "bad",
    [
        {"buffer_minutes": -1},
        {"venues": {"a": 1, "A": 2}},
        {"default_minutes": 721},
        {"venues": {"place": False}},
    ],
)
def test_invalid_local_estimates_rejected(bad):
    with pytest.raises(ValueError):
        TransportConfig.model_validate(bad)


async def test_export_private_ics_stable_uid_and_utf8_folding(travel, client):
    raw = client.get_events.return_value[0]
    raw["heading"] = "Øvelse, ny; sted\\lag" + "å" * 80 + "\r\nATTENDEE:private"
    export = await travel.calendar()
    assert export.count == 1 and export.skipped_without_end == 0
    lines = export.ics.split("\r\n")
    assert all(len(line.encode()) <= 75 for line in lines)
    assert "DTSTART:20270105T150000Z" in lines
    assert "DTEND:20270105T163000Z" in lines
    assert "CLASS:PRIVATE" in lines
    assert r"Øvelse\, ny\; sted\\lag" in export.ics
    assert not any(line.startswith("ATTENDEE:") for line in lines)
    assert all(
        value not in export.ics for value in [MEMBER_ID, EVENT_ID, "child-a", "Bring equipment"]
    )
    again = await travel.calendar(tentative=True)
    assert again.count == 2 and "STATUS:TENTATIVE" in again.ics
    assert next(line for line in lines if line.startswith("UID:")) in again.ics


async def test_export_bad_end_is_explicit(travel, client):
    client.get_events.return_value[0]["endTimestamp"] = None
    export = await travel.calendar()
    assert export.count == 0 and export.skipped_without_end == 1


def test_export_ics_never_overwrites(travel, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_with_service", lambda action: action(travel))
    output = tmp_path / "test.ics"
    args = ["calendar", "--output", str(output)]
    runner = CliRunner()
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert output.stat().st_mode & 0o777 == 0o600
    assert output.read_bytes().endswith(b"END:VCALENDAR\r\n")
    assert runner.invoke(cli.app, args).exit_code == 1


def fake_calendar(tmp_path, monkeypatch, body):
    helper = tmp_path / "fake-calendar"
    helper.write_text(
        '#!/bin/sh\n[ "$1" = busy ] || exit 77\n[ -z "$SPOND_PASSWORD" ] || exit 1\n' + body
    )
    helper.chmod(0o700)
    monkeypatch.setenv("SPOND_CALENDAR_HELPER", str(helper))
    monkeypatch.setenv("SPOND_PASSWORD", "test-secret")


def test_local_busy_helper_and_fallback(travel, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_with_service", lambda action: action(travel))
    runner = CliRunner()
    data = [{"start": "2027-01-05T16:00:00+01:00", "end": "2027-01-05T17:00:00+01:00"}]
    fake_calendar(tmp_path, monkeypatch, "echo '" + json.dumps(data) + "'")
    result = runner.invoke(cli.app, ["conflicts", "--apple-calendar"])
    assert result.exit_code == 0, result.output
    assert len(json.loads(result.stdout)) == 1
    fake_calendar(tmp_path, monkeypatch, "exit 77")
    assert runner.invoke(cli.app, ["conflicts", "--apple-calendar"]).exit_code == 1
    report = runner.invoke(cli.app, ["morning", "--apple-calendar", "--text"])
    assert "Apple Kalender" in report.stdout and "Avreise" in report.stdout


async def test_invalid_busy_helper_data_is_not_treated_as_empty(tmp_path, monkeypatch):
    fake_calendar(tmp_path, monkeypatch, "echo 'not-a-json-array'")
    with pytest.raises(ConfigurationError):
        await apple_busy(Window.upcoming(NOW, 1))
