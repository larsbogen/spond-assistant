from __future__ import annotations

from pathlib import Path

import pytest

from spond_assistant.config import (
    FamilyConfig,
    load_family_config,
    load_settings,
    parse_bool,
    parse_log_level,
)
from spond_assistant.errors import ConfigurationError


def test_load_family_yaml_uses_stable_ids(tmp_path: Path) -> None:
    path = tmp_path / "family.yaml"
    path.write_text(
        """
groups:
  team: {id: G1, label: Team}
people:
  person: {member_id: M1, group_ids: [G1]}
recipients:
  recipient: {member_id: M2, group_id: G1}
""",
        encoding="utf-8",
    )
    family = load_family_config(path)
    assert family.person("PERSON").member_id == "M1"
    assert family.group("team").id == "G1"
    assert family.recipient("recipient").group_id == "G1"


def test_rejects_duplicate_stable_ids() -> None:
    with pytest.raises(ValueError, match="unique"):
        FamilyConfig.model_validate(
            {
                "groups": {
                    "one": {"id": "G1", "label": "One"},
                    "two": {"id": "G1", "label": "Two"},
                }
            }
        )


def test_rejects_unknown_group_reference() -> None:
    with pytest.raises(ValueError, match="referenced"):
        FamilyConfig.model_validate(
            {"people": {"one": {"member_id": "M1", "group_ids": ["missing"]}}}
        )


def test_missing_config_is_safe(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="not found"):
        load_family_config(tmp_path / "missing.yaml")


def test_invalid_yaml_is_safe(tmp_path: Path) -> None:
    path = tmp_path / "family.yaml"
    path.write_text("groups: [", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="invalid"):
        load_family_config(path)


@pytest.mark.parametrize("value", ["true", "1", "YES", "on"])
def test_parse_bool_true(value: str) -> None:
    assert parse_bool(value, name="TEST") is True


@pytest.mark.parametrize("value", ["false", "0", "NO", "off"])
def test_parse_bool_false(value: str) -> None:
    assert parse_bool(value, name="TEST") is False


@pytest.mark.parametrize(("raw", "expected"), [("debug", "DEBUG"), (" Warning ", "WARNING")])
def test_parse_log_level_normalizes(raw: str, expected: str) -> None:
    assert parse_log_level(raw, name="TEST") == expected


def test_invalid_log_level_is_safe() -> None:
    with pytest.raises(ConfigurationError, match="TEST must be one of"):
        parse_log_level("verbose", name="TEST")


def test_invalid_log_level_env_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "family.yaml"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("SPOND_USERNAME", "example.invalid")
    monkeypatch.setenv("SPOND_PASSWORD", "not-secret")
    monkeypatch.setenv("SPOND_CONFIG", str(path))
    monkeypatch.setenv("SPOND_LOG_LEVEL", "verbose")
    with pytest.raises(ConfigurationError, match="SPOND_LOG_LEVEL must be one of"):
        load_settings()


def test_settings_default_to_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "family.yaml"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("SPOND_USERNAME", "example.invalid")
    monkeypatch.setenv("SPOND_PASSWORD", "not-secret")
    monkeypatch.setenv("SPOND_CONFIG", str(path))
    monkeypatch.delenv("SPOND_READ_ONLY", raising=False)
    assert load_settings().read_only is True


def test_credentials_required(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "family.yaml"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("SPOND_CONFIG", str(path))
    monkeypatch.delenv("SPOND_USERNAME", raising=False)
    monkeypatch.delenv("SPOND_PASSWORD", raising=False)
    with pytest.raises(ConfigurationError, match="must be set"):
        load_settings()
