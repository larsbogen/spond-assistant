"""Environment and local YAML configuration."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, TypeVar, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .errors import ConfigurationError

DEFAULT_CONFIG_PATH = Path("~/.config/spond-assistant/family.yaml").expanduser()
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GroupMapping(StrictModel):
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)


class PersonMapping(StrictModel):
    member_id: str = Field(min_length=1)
    group_ids: list[str] = Field(min_length=1)
    # A person can have a different member record in each team.
    member_ids: dict[str, str] = Field(default_factory=dict)

    def member_for(self, group_id: str) -> str:
        return self.member_ids.get(group_id, self.member_id)


class RecipientMapping(StrictModel):
    member_id: str = Field(min_length=1)
    group_id: str = Field(min_length=1)


Minutes = Annotated[int, Field(ge=0, le=720, strict=True)]


class TransportConfig(StrictModel):
    default_minutes: Minutes | None = None
    buffer_minutes: Minutes = 0
    venues: dict[str, Minutes] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_venues(self) -> TransportConfig:
        keys = {key.strip().casefold() for key in self.venues}
        if "" in keys or len(keys) != len(self.venues):
            raise ValueError("Venue names must be unique and non-blank.")
        return self


class FamilyConfig(StrictModel):
    transport: TransportConfig = Field(default_factory=TransportConfig)
    groups: dict[str, GroupMapping] = Field(default_factory=dict)
    people: dict[str, PersonMapping] = Field(default_factory=dict)
    recipients: dict[str, RecipientMapping] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_stable_mappings(self) -> FamilyConfig:
        for aliases in (self.groups.keys(), self.people.keys(), self.recipients.keys()):
            if any(not name or name.strip() != name for name in aliases) or len(
                {name.casefold() for name in aliases}
            ) != len(aliases):
                raise ValueError("aliases must be unique and non-blank")
        for person in self.people.values():
            if set(person.member_ids) - set(person.group_ids) or len(person.group_ids) != len(
                set(person.group_ids)
            ):
                raise ValueError("member overrides require unique configured groups")
            if any(not person.member_for(group).strip() for group in person.group_ids):
                raise ValueError("member IDs cannot be blank")
        group_ids = [group.id for group in self.groups.values()]
        if len(group_ids) != len(set(group_ids)):
            raise ValueError("group IDs must be unique")
        member_ids = [
            (group, person.member_for(group))
            for person in self.people.values()
            for group in person.group_ids
        ]
        if len(member_ids) != len(set(member_ids)):
            raise ValueError("person member IDs must be unique")
        known = set(group_ids)
        referenced = {
            group_id for person in self.people.values() for group_id in person.group_ids
        } | {recipient.group_id for recipient in self.recipients.values()}
        missing = referenced - known
        if missing:
            raise ValueError("all referenced group IDs must exist in groups")
        return self

    def person(self, alias: str) -> PersonMapping:
        return _lookup_alias(self.people, alias, "person")

    def group(self, alias_or_id: str) -> GroupMapping:
        by_alias = _lookup_alias_optional(self.groups, alias_or_id)
        if by_alias is not None:
            return by_alias
        key = alias_or_id.casefold()
        matches = [
            group
            for group in self.groups.values()
            if group.id == alias_or_id or group.label.casefold() == key
        ]
        if len(matches) == 1:
            return matches[0]
        raise ConfigurationError(
            "Unknown or ambiguous group; use an alias or stable ID from family YAML."
        )

    def recipient(self, alias: str) -> RecipientMapping:
        direct = _lookup_alias_optional(self.recipients, alias)
        if direct is not None:
            return direct
        person = _lookup_alias_optional(self.people, alias)
        if person is not None and len(person.group_ids) == 1:
            return RecipientMapping(
                member_id=person.member_for(person.group_ids[0]), group_id=person.group_ids[0]
            )
        raise ConfigurationError(
            "Unknown or ambiguous recipient; configure recipients.<alias> in family YAML."
        )


class Settings(StrictModel):
    username: str = Field(repr=False)
    password: str = Field(repr=False)
    state_dir: Path = Path("~/.local/state/spond-assistant").expanduser()
    family: FamilyConfig
    read_only: bool = True
    request_timeout: float = Field(default=20.0, gt=0, le=120)
    max_retries: int = Field(default=2, ge=0, le=5)
    rate_limit_per_second: float = Field(default=2.0, gt=0, le=20)
    log_level: str = "INFO"
    todoist_token: str = Field(default="", repr=False)
    todoist_project_id: str | None = None
    mcp_auth_token: str = Field(default="", repr=False)
    host: str = "127.0.0.1"
    port: int = Field(default=8080, ge=1, le=65535)


M = TypeVar("M")


def _lookup_alias_optional(mapping: dict[str, M], alias: str) -> M | None:
    key = alias.casefold()
    matches = [value for name, value in mapping.items() if name.casefold() == key]
    return matches[0] if len(matches) == 1 else None


def _lookup_alias(mapping: dict[str, M], alias: str, kind: str) -> M:
    result = _lookup_alias_optional(mapping, alias)
    if result is None:
        raise ConfigurationError(f"Unknown {kind} alias in family YAML.")
    return result


def parse_log_level(value: str, *, name: str) -> str:
    normalized = value.strip().upper()
    if normalized not in LOG_LEVELS:
        raise ConfigurationError(f"{name} must be one of {', '.join(LOG_LEVELS)}.")
    return normalized


def parse_bool(value: str, *, name: str) -> bool:
    normalized = value.strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(f"{name} must be true or false.")


def load_family_config(path: Path) -> FamilyConfig:
    if not path.exists():
        raise ConfigurationError(
            f"Family configuration not found at {path}. Run spond setup first."
        )
    try:
        loaded: object = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, dict):
            raise ConfigurationError("Family configuration root must be a YAML mapping.")
        raw = cast(dict[str, object], loaded)
        return FamilyConfig.model_validate(raw)
    except OSError as exc:
        raise ConfigurationError("Could not read family configuration.") from exc
    except (yaml.YAMLError, ValidationError) as exc:
        raise ConfigurationError("Family configuration is invalid.") from exc


def load_settings(*, require_credentials: bool = True, setup: bool = False) -> Settings:
    username = os.getenv("SPOND_USERNAME", "")
    password = os.getenv("SPOND_PASSWORD", "")
    if require_credentials and (not username or not password):
        raise ConfigurationError("SPOND_USERNAME and SPOND_PASSWORD must be set.")
    config_path = Path(os.getenv("SPOND_CONFIG", str(DEFAULT_CONFIG_PATH))).expanduser()
    family = FamilyConfig() if setup else load_family_config(config_path)
    try:
        return Settings(
            username=username,
            password=password,
            family=family,
            state_dir=Path(
                os.getenv("SPOND_STATE_DIR", "~/.local/state/spond-assistant")
            ).expanduser(),
            read_only=parse_bool(os.getenv("SPOND_READ_ONLY", "true"), name="SPOND_READ_ONLY"),
            request_timeout=float(os.getenv("SPOND_TIMEOUT_SECONDS", "20")),
            max_retries=int(os.getenv("SPOND_MAX_RETRIES", "2")),
            rate_limit_per_second=float(os.getenv("SPOND_RATE_LIMIT_PER_SECOND", "2")),
            log_level=parse_log_level(os.getenv("SPOND_LOG_LEVEL", "INFO"), name="SPOND_LOG_LEVEL"),
            todoist_token=os.getenv("TODOIST_API_TOKEN", "").strip(),
            todoist_project_id=os.getenv("SPOND_TODOIST_PROJECT_ID", "").strip() or None,
            mcp_auth_token=os.getenv("MCP_AUTH_TOKEN", ""),
            host=os.getenv("SPOND_HTTP_HOST", "127.0.0.1"),
            port=int(os.getenv("SPOND_HTTP_PORT", os.getenv("PORT", "8080"))),
        )
    except (ValueError, ValidationError) as exc:
        raise ConfigurationError("Environment configuration is invalid.") from exc
