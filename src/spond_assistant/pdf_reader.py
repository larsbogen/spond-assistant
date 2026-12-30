"""Extract text locally with Poppler. No attachment files or credentials reach disk."""

from __future__ import annotations

import asyncio
import shutil
from contextlib import suppress
from dataclasses import dataclass

from .errors import ConfigurationError, SpondAssistantError

MAX_PAGE = 10_000
TEXT_LIMIT = 15_000
_TIMEOUT = 10.0
_CHUNK = 64 * 1024


class PDFReadError(SpondAssistantError):
    """The attachment or selected page could not be read."""


@dataclass(frozen=True)
class PDFText:
    text: str
    truncated: bool


def find_pdftotext() -> str | None:
    # Raycast and MCP clients often launch with a minimal PATH on macOS.
    return shutil.which("pdftotext") or shutil.which(
        "pdftotext", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    )


async def _feed(writer: asyncio.StreamWriter, data: bytes) -> None:
    try:
        for offset in range(0, len(data), _CHUNK):
            writer.write(data[offset : offset + _CHUNK])
            await writer.drain()
    except (BrokenPipeError, ConnectionResetError):
        # Invalid documents can make Poppler exit before consuming all input.
        pass
    finally:
        writer.close()


async def _convert(command: list[str], data: bytes) -> PDFText:
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    )
    assert process.stdin is not None and process.stdout is not None
    writer = asyncio.create_task(_feed(process.stdin, data))
    # One extra byte distinguishes long output even for four-byte UTF-8 characters.
    try:
        try:
            raw = await process.stdout.readexactly(4 * TEXT_LIMIT + 1)
            truncated = True
        except asyncio.IncompleteReadError as end:
            raw = end.partial
            truncated = False
            if await process.wait() != 0:
                raise PDFReadError(
                    "Kunne ikke lese PDF-en. Sjekk filen, passordbeskyttelsen og sidetallet."
                ) from None
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
        # Full stdout can pause the asyncio transport even if the child already exited.
        while await process.stdout.read(_CHUNK):
            pass
        await process.wait()
        await writer

    decoded = raw.decode("utf-8", errors="replace").replace("\f", "\n")
    text = "".join(c for c in decoded if c.isprintable() or c in "\n\t").strip()
    return PDFText(text=text[:TEXT_LIMIT], truncated=truncated or len(text) > TEXT_LIMIT)


async def extract_pdf(data: bytes, page: int | None = None) -> PDFText:
    """Read a PDF or a single 1-based page. Scans without a text layer give empty text."""
    if page is not None and (type(page) is not int or not 1 <= page <= MAX_PAGE):
        raise PDFReadError(f"Velg et sidetall fra 1 til {MAX_PAGE}.")
    if not data.startswith(b"%PDF-"):
        raise PDFReadError("Vedlegget er ikke en PDF.")
    executable = find_pdftotext()
    if not executable:
        raise ConfigurationError("PDF-lesing krever pdftotext fra Poppler.")
    command = [executable, "-q", "-layout", "-enc", "UTF-8", "-eol", "unix"]
    if page is not None:
        command.extend(["-f", str(page), "-l", str(page)])
    try:
        async with asyncio.timeout(_TIMEOUT):
            return await _convert([*command, "-", "-"], data)
    except TimeoutError:
        raise PDFReadError("Tidsfristen for PDF-lesing ble overskredet.") from None
    except OSError:
        raise PDFReadError("Kunne ikke kjøre den lokale PDF-leseren.") from None
