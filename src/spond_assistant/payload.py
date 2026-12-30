"""Narrow untrusted Spond JSON and reject conflicting group identifiers."""

from typing import cast

from .errors import UpstreamError

Row = dict[str, object]


def rows(value: object) -> list[Row]:
    if not isinstance(value, list) or not all(
        isinstance(row, dict) for row in cast(list[object], value)
    ):
        raise UpstreamError("Ugyldig svar fra Spond.")
    return cast(list[Row], value)


def nested_row(value: object) -> Row:
    return cast(Row, value) if isinstance(value, dict) else {}


def text_value(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def group_id_of(row: Row) -> str:
    nested = nested_row(row.get("group")).get("id")
    identifier = row.get("groupId", nested)
    if nested is not None and nested != identifier:
        return ""
    return identifier if isinstance(identifier, str) else ""


def group_conflicts(row: Row, group_id: str) -> bool:
    return ("groupId" in row or "group" in row) and group_id_of(row) != group_id
