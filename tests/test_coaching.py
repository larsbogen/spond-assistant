import json
from datetime import UTC, datetime

import pytest
from typer.testing import CliRunner

from spond_assistant import cli
from spond_assistant.config import FamilyConfig
from spond_assistant.errors import IncompleteResultsError, NotFoundError
from spond_assistant.service import SpondService


@pytest.fixture
def team(service, client):
    family = FamilyConfig.model_validate({"groups": {"lag": {"id": "team-a", "label": "Lag"}}})
    event = {
        "id": "event-a",
        "heading": "Trening",
        "cancelled": False,
        "startTimestamp": "2027-01-05T16:00:00+01:00",
        "endTimestamp": "2027-01-05T17:15:00+01:00",
        "recipients": {"group": {"id": "team-a"}},
        "responses": {
            "acceptedIds": ["a", "c"],
            "unansweredIds": ["b"],
            "declinedIds": [],
            "waitinglistIds": [],
        },
        "description": "private notes",
        "comments": ["secret comment"],
    }
    client.get_events.return_value = [event]
    client.get_event.return_value = event
    client.get_groups.return_value = [
        {
            "id": "team-a",
            "name": "Lag",
            "members": [
                {"id": "a", "firstName": "Ada", "lastName": "Test", "phoneNumber": "secret phone"},
                {
                    "id": "b",
                    "firstName": "Bo",
                    "lastName": "Test",
                    "guardians": [{"id": "secret guardian"}],
                },
                {"id": "c", "firstName": "Kim", "lastName": "Test", "roles": ["coach"]},
                {"id": "not-invited", "firstName": "Other"},
            ],
            "roles": [{"id": "coach", "name": "Trener"}, {"id": "hidden", "name": "Other"}],
        }
    ]
    return SpondService(service.api, family, clock=lambda: datetime(2026, 12, 29, 12, tzinfo=UTC))


async def test_coach_invited_members_only_and_names_opt_in(team):
    (report,) = await team.coach("lag", 14)
    assert report.counts == {
        "accepted": 2,
        "declined": 0,
        "unanswered": 1,
        "waiting": 0,
        "unknown": 0,
    }
    assert report.names is None and "Ada" not in report.model_dump_json()
    (named,) = await team.coach("lag", 14, names=True)
    assert named.names["accepted"] == ["Ada Test", "Kim Test"]
    assert named.names["unanswered"] == ["Bo Test"]
    assert "Other" not in named.model_dump_json()


async def test_no_guessing_contradictory_or_missing_members(team, client):
    response = client.get_event.return_value["responses"]
    response.update(declinedIds=["a"], waitinglistIds=["missing"])
    (report,) = await team.coach("lag", 14, names=True)
    assert report.names["unknown"] == ["Ada Test"]
    assert report.names["accepted"] == ["Kim Test"]
    assert report.counts["waiting"] == 1 and report.unresolved == 1
    with pytest.raises(IncompleteResultsError):
        await team.trenas("lag", "event-a")


async def test_unknown_id_list_never_reveals_an_uninvited_name(team, client):
    client.get_event.return_value["responses"]["otherIds"] = ["not-invited"]
    (named,) = await team.coach("lag", 14, names=True)
    assert named.counts["unknown"] == 1 and named.unresolved == 1
    assert "Other" not in named.model_dump_json()
    with pytest.raises(IncompleteResultsError):
        await team.trenas("lag", "event-a")


async def test_embedded_only_participant_is_not_exported_as_a_player(team, client):
    client.get_groups.return_value[0]["members"].pop(2)
    client.get_event.return_value["recipients"]["group"]["members"] = [
        {"id": "c", "firstName": "Kim", "lastName": "Test"}
    ]
    with pytest.raises(IncompleteResultsError):
        await team.trenas("lag", "event-a")


@pytest.mark.parametrize(
    "patch",
    [
        {"cancelled": True},
        {"responses": None},
        {"participantsHidden": True},
        {"responses": {"acceptedIds": ["missing"]}},
        {"responses": {"acceptedIds": ["a", "a"]}},
        {"responses": {"unansweredIds": "wrong"}},
        {"responses": {"acceptedIds": []}},
        {"endTimestamp": "2026-01-01T00:00:00Z"},
        {"endTimestamp": "malformed"},
    ],
)
async def test_reject_bad_export(team, client, patch):
    client.get_event.return_value.update(patch)
    with pytest.raises(IncompleteResultsError):
        await team.trenas("lag", "event-a")


async def test_wrong_group_or_event_cannot_export(team, client):
    with pytest.raises(NotFoundError):
        await team.trenas("lag", "wrong")
    client.get_event.return_value["recipients"]["group"]["id"] = "wrong"
    with pytest.raises(NotFoundError):
        await team.trenas("lag", "event-a")
    client.get_groups.assert_not_called()


def test_trenas_private_output_and_no_overwrite(team, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_with_service", lambda action: action(team))
    path = tmp_path / "training.trenas.json"
    args = ["trenas", "event-a", "--group", "lag", "--output", str(path)]
    runner = CliRunner()
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert "Ada" not in result.output
    data = path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    assert all(
        k not in data for k in ("secret", "private", "Other", "not-invited", "phone", "guardians")
    )
    file = json.loads(data)
    assert file["version"] == 1 and file["fetchedAt"] == "2026-12-29T13:00:00+01:00"
    group = file["event"]["recipients"]["group"]
    assert group["roles"] == [{"id": "coach", "name": "Trener"}]
    assert [m["id"] for m in group["members"]] == ["a", "b", "c"]
    assert file["event"]["responses"]["unansweredIds"] == ["b"]
    assert file["event"]["endTimestamp"] == "2027-01-05T17:15:00+01:00"
    path.write_text("keep")
    assert runner.invoke(cli.app, args).exit_code == 1 and path.read_text() == "keep"
