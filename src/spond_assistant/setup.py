"""Interactive, local-only alias selection and non-interactive diagnostics."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, cast

import typer
import yaml
from pydantic import BaseModel

from .calendar import calendar_helper
from .config import (
    DEFAULT_CONFIG_PATH,
    FamilyConfig,
    GroupMapping,
    PersonMapping,
    RecipientMapping,
    load_settings,
)
from .errors import ConfigurationError, SpondAssistantError
from .factory import create_service
from .pdf_reader import find_pdftotext


def config_path() -> Path:
    return Path(os.getenv("SPOND_CONFIG", str(DEFAULT_CONFIG_PATH))).expanduser()


def _members(group: dict[str, Any]) -> list[dict[str, Any]]:
    members: object = group.get("members", [])
    if not isinstance(members, list):
        raise ConfigurationError("Gruppen mangler en lesbar medlemsliste.")
    rows: list[dict[str, Any]] = []
    for item in cast(list[object], members):
        if isinstance(item, dict):
            row = cast(dict[str, Any], item)
            if row.get("id"):
                rows.append(row)
    return rows


def _choose(names: list[str], title: str) -> int | None:
    for number, name in enumerate(names, 1):
        typer.echo(f"{number}. {''.join(c for c in name if c.isprintable())}")
    while True:
        choice: int = typer.prompt(f"{title} (0 for å avslutte)", type=int, default=0)
        if 0 <= choice <= len(names):
            return choice - 1 if choice else None
        typer.echo("Velg et nummer fra listen.")


def _alias(title: str) -> str:
    while True:
        alias = str(typer.prompt(title)).strip().casefold()
        if alias:
            return alias


def choose_family(directory: list[dict[str, Any]]) -> FamilyConfig:
    groups: dict[str, GroupMapping] = {}
    people: dict[str, PersonMapping] = {}
    recipients: dict[str, RecipientMapping] = {}
    remaining = [g for g in directory if g.get("id")]
    while remaining:
        choice = _choose([str(g.get("name") or "Gruppe") for g in remaining], "Velg gruppe")
        if choice is None:
            break
        group = remaining.pop(choice)
        key = _alias("Lokalt gruppealias")
        if key in groups:
            raise ConfigurationError("Gruppealiaset er allerede brukt.")
        gid = str(group["id"])
        groups[key] = GroupMapping(id=gid, label=str(group.get("name") or key))
        members = _members(group)
        while members:
            names = [
                " ".join(str(m.get(k) or "") for k in ("firstName", "lastName")).strip()
                or "Ukjent medlem"
                for m in members
            ]
            selected = _choose(names, "Velg medlem")
            if selected is None:
                break
            member = members.pop(selected)
            mid = str(member["id"])
            if typer.confirm("Kun meldingsmottaker?", default=False):
                recipient = _alias("Mottakeralias")
                if recipient in recipients or recipient in people:
                    raise ConfigurationError("Mottakeraliaset er allerede brukt.")
                recipients[recipient] = RecipientMapping(member_id=mid, group_id=gid)
                continue
            alias = _alias("Personalias (bruk samme alias for samme person i flere lag)")
            existing = people.get(alias)
            if alias in recipients or (existing and gid in existing.group_ids):
                raise ConfigurationError(
                    "Aliaset er allerede brukt i denne gruppen eller for en mottaker."
                )
            if existing:
                if not typer.confirm(f"Koble til samme person som {alias}?"):
                    raise ConfigurationError("Avbrutt. Ingen fil ble skrevet.")
                people[alias] = PersonMapping(
                    member_id=existing.member_id,
                    group_ids=[*existing.group_ids, gid],
                    member_ids={**existing.member_ids, gid: mid},
                )
            else:
                people[alias] = PersonMapping(member_id=mid, group_ids=[gid])
    if not groups:
        raise ConfigurationError("Ingen grupper valgt. Ingen fil ble skrevet.")
    return FamilyConfig(groups=groups, people=people, recipients=recipients)


async def setup(path: Path) -> None:
    if path.exists():
        raise ConfigurationError("Filen finnes allerede. Bruk --output med en ny filsti.")
    service = create_service(load_settings(setup=True))
    try:
        directory = await service.directory()
    finally:
        await service.close()
    typer.echo("Navn vises lokalt. Bruk korte alias uten personopplysninger.")
    try:
        family = choose_family(directory)
    except ValueError as exc:
        raise ConfigurationError("Ugyldig kobling. Ingen fil ble skrevet.") from exc
    if not typer.confirm(f"Lagre {len(family.groups)} grupper og {len(family.people)} personer?"):
        return
    try:
        path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        with open(path, "x", encoding="utf-8", opener=_private_open) as stream:
            yaml.safe_dump(family.model_dump(exclude_defaults=True), stream, allow_unicode=True)
    except OSError as exc:
        raise ConfigurationError("Kunne ikke opprette en ny konfigurasjonsfil.") from exc
    typer.echo(f"Lagret i {path}. Kjør spond doctor --online for å sjekke koblingene.")


def _private_open(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


class Diagnosis(BaseModel):
    credentials_present: bool
    todoist_token_present: bool
    calendar_helper_available: bool
    pdf_reader_available: bool
    travel_venues: int = 0
    read_only: bool | None = None
    groups: int = 0
    people: int = 0
    online_verified: bool = False
    issues: list[str]


async def diagnose(online: bool) -> Diagnosis:
    credentials = bool(os.getenv("SPOND_USERNAME") and os.getenv("SPOND_PASSWORD"))
    helper = calendar_helper()
    report = Diagnosis(
        credentials_present=credentials,
        todoist_token_present=bool(os.getenv("TODOIST_API_TOKEN", "").strip()),
        calendar_helper_available=helper.is_file() and os.access(helper, os.X_OK),
        pdf_reader_available=find_pdftotext() is not None,
        issues=[],
    )
    if not credentials:
        report.issues.append("Sett SPOND_USERNAME og SPOND_PASSWORD i prosessmiljøet.")
    try:
        settings = load_settings(require_credentials=False)
        family = settings.family
        report.read_only = settings.read_only
        report.groups = len(family.groups)
        report.people = len(family.people)
        report.travel_venues = len(family.transport.venues)
        if not family.people:
            report.issues.append("Ingen personer er satt opp. Kjør spond setup med en ny filsti.")
        if config_path().stat().st_mode & 0o077:
            report.issues.append("Begrens tilgangen til konfigurasjonsfilen med chmod 600.")
        if any(g.id == "SPOND_GROUP_ID" for g in family.groups.values()):
            report.issues.append("Erstatt eksempelverdiene med egne koblinger.")
        if online and credentials:
            service = create_service(settings)
            try:
                directory = await service.directory()
            finally:
                await service.close()
            available = {g["id"]: {m["id"] for m in _members(g)} for g in directory if g.get("id")}
            missing_groups = sum(g.id not in available for g in family.groups.values())
            pairs = [
                (gid, p.member_for(gid)) for p in family.people.values() for gid in p.group_ids
            ]
            pairs.extend((r.group_id, r.member_id) for r in family.recipients.values())
            missing = sum(member not in available.get(gid, set()) for gid, member in pairs)
            if missing_groups or missing:
                report.issues.append(
                    f"Manglende grupper: {missing_groups}. Ukjente medlemskoblinger: {missing}."
                )
            else:
                report.online_verified = True
    except SpondAssistantError as exc:
        report.issues.append(str(exc))
    except OSError:
        report.issues.append("Kontroller filtilgangen.")
    return report
