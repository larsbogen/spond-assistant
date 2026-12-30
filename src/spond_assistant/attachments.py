"""Map scoped Spond content to stable references. Never accept a download URL from a caller."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from typing import Literal, cast
from urllib.parse import unquote, urlsplit

from . import attachment_http, pdf_reader
from .api import SafeSpondAPI
from .errors import NotFoundError, SpondAssistantError
from .models import Attachment, AttachmentResult
from .payload import Row, group_conflicts, nested_row, text_value

Source = Literal["post", "comment", "chat"]
Kind = Literal["pdf", "image", "video", "file"]
_REFERENCE = re.compile(r"(?:(?:post|comment)|chat:([a-f0-9]{16})):[a-f0-9]{24}")


def _fingerprint(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:24]


def chat_key(group_id: str, chat_id: str) -> str:
    return _fingerprint(group_id, chat_id)[:16]


def validate_reference(identifier: str, page: int | None) -> str | None:
    """Return the chat key, if present, after validating both inputs before any I/O."""
    if page is not None and (type(page) is not int or not 1 <= page <= pdf_reader.MAX_PAGE):
        raise SpondAssistantError(f"Velg et sidetall fra 1 til {pdf_reader.MAX_PAGE}.")
    match = _REFERENCE.fullmatch(identifier)
    if not match:
        raise NotFoundError("Bruk en vedleggs-ID fra en Spond-oversikt.")
    return match.group(1)


def _files(value: object) -> Iterator[Row]:
    if isinstance(value, list):
        for item in cast(list[object], value):
            if row := nested_row(item):
                yield row


def _candidates(row: Row, group_id: str, chat_id: str | None) -> Iterator[tuple[Row, Kind]]:
    club = nested_row(row.get("clubMessage"))
    if chat_id and not group_conflicts(club, group_id) and club.get("chatId", chat_id) == chat_id:
        for file in _files(club.get("attachments")):
            yield file, "file"
    for key in ("attachments", "media"):
        for file in _files(row.get(key)):
            yield file, "file"
    for image in _files(row.get("images")):
        yield image, "image"
    if image := nested_row(row.get("image")):
        yield image, "image"


def _kind(file: Row, name: str, path: str, default: Kind) -> Kind:
    tag = text_value(file.get("type")).upper()
    if (
        file.get("type") == 2
        or tag in {"PDF", "APPLICATION/PDF"}
        or name.lower().endswith(".pdf")
        or path.lower().endswith(".pdf")
    ):
        return "pdf"
    if tag == "VIDEO":
        return "video"
    if tag == "IMAGE":
        return "image"
    return default


def extract_attachments(
    row: Row,
    source: Source,
    group_id: str,
    owner_id: str,
    *,
    post_id: str | None = None,
    chat_id: str | None = None,
) -> list[Attachment]:
    """Identify files by source and storage path, independent of order and signed query."""
    prefix = f"chat:{chat_key(group_id, chat_id)}" if chat_id else source
    results: dict[str, Attachment] = {}
    for file, default in _candidates(row, group_id, chat_id):
        if group_conflicts(file, group_id) or (chat_id and file.get("chatId", chat_id) != chat_id):
            continue
        url = text_value(file.get("media")) or text_value(file.get("url"))
        if not url or not attachment_http.trusted_url(url):
            continue
        path = unquote(urlsplit(url).path)
        title = text_value(file.get("title")) or text_value(file.get("name"))
        title = title.partition("?")[0].partition("#")[0].replace("\\", "/").rsplit("/", 1)[-1]
        name = "".join(c for c in title if c.isprintable()).strip() or path.rsplit("/", 1)[-1]
        kind = _kind(file, name, path, default)
        key = _fingerprint(prefix, group_id, post_id, owner_id, file.get("id"), path, name, kind)
        identifier = f"{prefix}:{key}"
        results[identifier] = Attachment(id=identifier, name=name[:240], kind=kind, url=url)
    return list(results.values())


async def read_attachment(
    api: SafeSpondAPI, attachment: Attachment, page: int | None
) -> AttachmentResult:
    if attachment.kind != "pdf":
        if page is not None:
            raise SpondAssistantError("Sidetall kan bare brukes for PDF-vedlegg.")
        url = attachment.url
        if "?" not in url and len(url) <= 500 and attachment_http.trusted_url(url):
            return AttachmentResult(attachment=attachment, link=url)
        return AttachmentResult(
            attachment=attachment, warnings=["Åpne vedlegget i Spond for å se filen."]
        )
    await api.rate_limiter.acquire()
    data = await attachment_http.download(attachment.url, timeout=api.timeout)
    result = await pdf_reader.extract_pdf(data, page)
    warnings: list[str] = []
    if result.truncated:
        warnings.append("Teksten er avkortet. Du kan be om én PDF-side om gangen.")
    elif not result.text:
        warnings.append("Fant ingen lesbar tekst. Skannede sider krever tekstgjenkjenning (OCR).")
    return AttachmentResult(
        attachment=attachment,
        text=result.text,
        truncated=result.truncated,
        page=page,
        warnings=warnings,
    )
