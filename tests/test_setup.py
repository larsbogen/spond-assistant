import json
import sys
from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from spond_assistant.cli import app
from spond_assistant.config import FamilyConfig, load_family_config

runner = CliRunner()


@pytest.fixture
def setup_env(tmp_path, monkeypatch):
    path = tmp_path / "settings" / "family.yaml"
    monkeypatch.setenv("SPOND_CONFIG", str(path))
    monkeypatch.setenv("SPOND_USERNAME", "fake-private-user")
    monkeypatch.setenv("SPOND_PASSWORD", "fake-private-password")
    service = AsyncMock()
    service.directory.return_value = [
        {"id": "G1", "name": "One", "members": [{"firstName": "Test person", "id": "A"}]},
        {"id": "G2", "name": "Two", "members": [{"firstName": "Test person", "id": "B"}]},
    ]
    monkeypatch.setattr("spond_assistant.setup.create_service", lambda settings: service)
    return path, service


def test_wizard_uses_stable_group_members_and_doctor_checks_them(setup_env):
    path, service = setup_env
    result = runner.invoke(app, ["setup"], input="1\nteam\n1\nn\nkid\n1\nclub\n1\nn\nkid\ny\ny\n")
    assert result.exit_code == 0, result.output
    assert "Test person" not in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    member = load_family_config(path).person("KID")
    assert member.member_for("G1") == "A" and member.member_for("G2") == "B"
    diagnosis = runner.invoke(app, ["doctor"])
    assert diagnosis.exit_code == 0, diagnosis.output
    assert not json.loads(diagnosis.stdout)["online_verified"]
    service.directory.assert_awaited_once()
    result = runner.invoke(app, ["doctor", "--online"])
    assert result.exit_code == 0 and json.loads(result.stdout)["online_verified"]
    assert "fake-private" not in result.output and "Test person" not in result.output
    service.directory.return_value = []
    result = runner.invoke(app, ["doctor", "--online"])
    assert result.exit_code == 1 and not json.loads(result.stdout)["online_verified"]
    assert service.close.await_count == 3


def test_wizard_never_replaces_a_file(setup_env):
    path, service = setup_env
    path.parent.mkdir()
    path.write_text("original")
    result = runner.invoke(app, ["setup"])
    assert result.exit_code == 1
    assert path.read_text() == "original"
    service.directory.assert_not_called()


def test_wizard_cancel_does_not_save(setup_env):
    path, _ = setup_env
    result = runner.invoke(app, ["setup"], input="1\nteam\n1\ny\ncoach\n0\nn\n")
    assert result.exit_code == 0 and not path.exists()


def test_doctor_reports_missing_config_and_credentials_without_network(setup_env, monkeypatch):
    path, service = setup_env
    monkeypatch.delenv("SPOND_PASSWORD")
    result = runner.invoke(app, ["doctor", "--online"])
    assert result.exit_code == 1 and len(json.loads(result.stdout)["issues"]) == 2
    assert "fake-private-user" not in result.output and not path.exists()
    service.directory.assert_not_called()


def test_doctor_checks_optional_integrations_without_executing_them(setup_env, monkeypatch):
    path, service = setup_env
    path.parent.mkdir()
    path.write_text("transport:\n  venues:\n    Test: 25\n")
    helper = path.parent / "bin" / "spond-calendar"
    helper.parent.mkdir()
    marker = path.parent / "executed"
    helper.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    helper.chmod(0o700)
    monkeypatch.setattr(sys, "prefix", str(path.parent))
    monkeypatch.delenv("SPOND_CALENDAR_HELPER", raising=False)
    monkeypatch.setenv("TODOIST_API_TOKEN", "fake-private-token")
    monkeypatch.setattr("spond_assistant.setup.find_pdftotext", lambda: str(helper))
    result = runner.invoke(app, ["doctor"])
    data = json.loads(result.stdout)
    assert data["calendar_helper_available"] and data["todoist_token_present"]
    assert data["pdf_reader_available"]
    assert data["travel_venues"] == 1
    assert not marker.exists() and "fake-private" not in result.output
    monkeypatch.setenv("SPOND_CALENDAR_HELPER", str(path.parent / "missing"))
    monkeypatch.setattr("spond_assistant.setup.find_pdftotext", lambda: None)
    missing = json.loads(runner.invoke(app, ["doctor"]).stdout)
    assert not missing["calendar_helper_available"] and not missing["pdf_reader_available"]
    service.directory.assert_not_called()


@pytest.mark.parametrize(
    "data",
    [
        {"groups": {"x": {"id": "1", "label": "X"}, "X": {"id": "2", "label": "Y"}}},
        {
            "groups": {"x": {"id": "1", "label": "X"}},
            "people": {"kid": {"member_id": "X", "group_ids": ["1"], "member_ids": {"2": "M"}}},
        },
    ],
)
def test_ambiguous_mappings_rejected(data):
    with pytest.raises(ValueError):
        FamilyConfig.model_validate(data)
