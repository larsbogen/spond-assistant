"""The only files used by the reader are the installed executables."""

import asyncio
import sys

import pytest

from spond_assistant import pdf_reader
from spond_assistant.errors import ConfigurationError
from spond_assistant.pdf_reader import MAX_PAGE, TEXT_LIMIT, PDFReadError, PDFText, extract_pdf


def sample_pdf(first="Terminliste", second="Oppmøte kl. 17.30") -> bytes:
    """Generate two pages with a built-in WinAnsi font and a real cross-reference table."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [4 0 R 6 0 R] /Count 2 >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    for label in (first, second):
        stream = f"BT /F1 16 Tf 45 740 Td ({label}) Tj ET".encode("cp1252")
        objects.extend(
            [
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                b"/Resources << /Font << /F1 3 0 R >> >> "
                + f"/Contents {len(objects) + 2} 0 R >>".encode(),
                f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream",
            ]
        )
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for num, obj in enumerate(objects, start=1):
        offsets.append(len(data))
        data.extend(f"{num} 0 obj\n".encode() + obj + b"\nendobj\n")
    start = len(data)
    data.extend(b"xref\n0 8\n0000000000 65535 f \n")
    for offset in offsets:
        data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size 8 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return bytes(data)


@pytest.mark.skipif(not pdf_reader.find_pdftotext(), reason="Poppler is not installed")
async def test_poppler_reads_both_pages_and_selects_one():
    result = await extract_pdf(sample_pdf())
    assert [line for line in result.text.splitlines() if line] == [
        "Terminliste",
        "Oppmøte kl. 17.30",
    ]
    assert not result.truncated
    assert await extract_pdf(sample_pdf(), 2) == PDFText("Oppmøte kl. 17.30", False)
    assert await extract_pdf(sample_pdf("", ""), 1) == PDFText("", False)
    with pytest.raises(PDFReadError):
        await extract_pdf(sample_pdf(), 3)
    with pytest.raises(PDFReadError):
        await extract_pdf(b"%PDF-1.4\ninvalid")


@pytest.mark.parametrize("page", [0, -1, True, 1.5, "1", MAX_PAGE + 1])
async def test_invalid_page_does_not_start_reader(page):
    with pytest.raises(PDFReadError, match="sidetall"):
        await extract_pdf(sample_pdf(), page)


async def test_signature_and_missing_program(monkeypatch):
    monkeypatch.setattr(pdf_reader, "find_pdftotext", lambda: None)
    with pytest.raises(PDFReadError, match="ikke en PDF"):
        await extract_pdf(b"<html>private</html>")
    with pytest.raises(ConfigurationError, match="pdftotext"):
        await extract_pdf(sample_pdf())


def test_macos_minimal_path(monkeypatch):
    def lookup(name, path=None):
        assert name == "pdftotext"
        if path and "/opt/homebrew/bin" in path.split(":"):
            return "/opt/homebrew/bin/pdftotext"
        return None

    monkeypatch.setattr(pdf_reader.shutil, "which", lookup)
    assert pdf_reader.find_pdftotext() == "/opt/homebrew/bin/pdftotext"


@pytest.fixture
def simulate(monkeypatch):
    launch = asyncio.create_subprocess_exec
    monkeypatch.setattr(pdf_reader, "find_pdftotext", lambda: "/local/pdftotext")
    monkeypatch.setenv("SPOND_PASSWORD", "private")

    def setup(script):
        processes = []

        async def start(*args, **kwargs):
            assert args[0] == "/local/pdftotext" and args[-2:] == ("-", "-")
            assert "SPOND_PASSWORD" not in kwargs["env"]
            assert kwargs["stderr"] is asyncio.subprocess.DEVNULL
            proc = await launch(sys.executable, "-I", "-c", script, **kwargs)
            processes.append(proc)
            return proc

        monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
        return processes

    return setup


@pytest.mark.parametrize("size", [TEXT_LIMIT, TEXT_LIMIT + 1, 1_000_000])
async def test_output_bound_is_in_characters(simulate, size):
    processes = simulate(
        "import sys; assert sys.stdin.buffer.read().startswith(b'%PDF-'); "
        f"sys.stdout.buffer.write(('ø' * {size}).encode())"
    )
    assert await extract_pdf(sample_pdf()) == PDFText("ø" * TEXT_LIMIT, size > TEXT_LIMIT)
    assert processes[0].returncode is not None


async def test_exit_failure_is_sanitized(simulate, caplog):
    simulate(
        "import sys; print('private text'); print('private stderr',file=sys.stderr); sys.exit(1)"
    )
    with pytest.raises(PDFReadError) as error:
        await extract_pdf(sample_pdf("private"))
    assert "private" not in str(error.value) + caplog.text


async def test_timeout_reaps_subprocess_even_when_stdin_is_blocked(simulate, monkeypatch):
    processes = simulate("import time; time.sleep(30)")
    monkeypatch.setattr(pdf_reader, "_TIMEOUT", 0.2)
    with pytest.raises(PDFReadError, match="Tidsfristen"):
        await extract_pdf(sample_pdf() + b" " * 1_000_000)
    assert processes[0].returncode is not None


async def test_cancellation_reaps_subprocess(simulate):
    processes = simulate("import time; time.sleep(30)")
    task = asyncio.create_task(extract_pdf(sample_pdf()))
    async with asyncio.timeout(3):
        while not processes:
            await asyncio.sleep(0.001)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert processes[0].returncode is not None
