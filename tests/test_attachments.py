"""Attachment discovery, scope revalidation and reading through both public interfaces."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from conftest import GROUP_ID
from spond_assistant import attachment_http, cli, mcp_server, pdf_reader
from spond_assistant.attachments import extract_attachments
from spond_assistant.briefing import render_digest, render_morning
from spond_assistant.errors import NotFoundError, SpondAssistantError
from spond_assistant.history import History
from test_pdf_reader import sample_pdf

ROOT = "https://spond.com/storage/"
PDF = ROOT + "upload/abc/Kamper%20h%C3%B8st.PDF"
CHAT = "SQUAD_7"
IMAGE = ROOT + "photo.jpg"
VIDEO = ROOT + "goal.m3u8"


@pytest.fixture
def shared(client):
    stamp = datetime.now(UTC).isoformat()
    post = client.wall_pages["PLAIN"][0]
    post["media"] = [
        {"type": "IMAGE", "url": IMAGE},
        {"type": "VIDEO", "url": VIDEO, "thumbnailUrl": ROOT + "ignore.jpg"},
    ]
    post["comments"] = [
        {
            "id": "parent",
            "timestamp": stamp,
            "text": "Program",
            "children": [
                {"id": "reply", "timestamp": stamp, "image": {"url": IMAGE}, "text": "Foto"}
            ],
        }
    ]
    client.get_chats.return_value = [
        {"id": CHAT, "type": "CLUB_MESSAGE", "groupId": GROUP_ID, "newestTimestamp": stamp}
    ]
    client.get_chat_messages.return_value = [
        {
            "msgNum": 1,
            "timestamp": stamp,
            "chatId": CHAT,
            "clubMessage": {
                "clubImage": ROOT + "ignore.png",
                "attachments": [{"id": "FILE1", "type": 2, "media": PDF + "?sig=secret"}],
            },
            "images": [{"url": IMAGE}],
        }
    ]
    return post


async def test_lists_show_files_without_urls_or_downloads(service, shared, monkeypatch):
    download = AsyncMock()
    monkeypatch.setattr(attachment_http, "download", download)
    thread = await service.post_comments(shared["id"])
    image, video = thread.post.attachments
    assert (image.kind, image.name) == ("image", "photo.jpg")
    assert (video.kind, video.name) == ("video", "goal.m3u8")
    (reply,) = thread.comments[1].attachments
    assert reply.kind == "image" and reply.id != image.id
    assert not thread.comments[0].attachments
    digest = await service.digest()
    by_kind = {i.kind: i.attachments for i in digest.items if i.attachments}
    assert by_kind["post"] == [image, video]
    assert by_kind["comment"] == [reply]
    doc, photo = by_kind["message"]
    assert doc.name == "Kamper høst.PDF" and doc.kind == "pdf"
    assert photo.kind == "image" and photo.id != image.id
    assert doc.model_dump() == {"id": doc.id, "name": doc.name, "kind": "pdf"}
    assert CHAT not in doc.id and GROUP_ID not in doc.id
    for output in (digest.model_dump_json(), repr(thread), render_digest(digest)):
        assert all(s not in output for s in (ROOT, "ignore.", "sig=secret", "FILE1"))
    assert "Vedlegg · Kamper høst.PDF" in render_morning(await service.morning())
    assert "Vedlegg · goal.m3u8" in render_digest(digest)
    download.assert_not_called()


async def test_links_only_and_stable_after_reordering(service, shared, monkeypatch):
    download = AsyncMock()
    monkeypatch.setattr(attachment_http, "download", download)
    thread = await service.post_comments(shared["id"])
    photo, video = thread.post.attachments
    shared["media"].reverse()
    assert (await service.attachment(video.id)).link == VIDEO
    assert (await service.attachment(thread.comments[1].attachments[0].id)).link == IMAGE
    with pytest.raises(SpondAssistantError, match="PDF"):
        await service.attachment(photo.id, page=1)
    shared["media"][1]["url"] = IMAGE + "?signed=secret"
    result = await service.attachment(photo.id)
    assert result.link is None and result.warnings and "secret" not in result.model_dump_json()
    download.assert_not_called()


@pytest.mark.parametrize("change", ["group", "deleted", "replaced", "untrusted"])
async def test_old_ids_cannot_read_another_file(service, shared, change):
    shared["attachments"] = [{"url": PDF}]
    ref = (await service.post_comments(shared["id"])).post.attachments[0].id
    if change == "group":
        shared["groupId"] = "OTHER"
    elif change == "deleted":
        del shared["attachments"]
    else:
        shared["attachments"][0]["url"] = (
            ROOT + "replacement.pdf" if change == "replaced" else "https://other.invalid/x.pdf"
        )
    with pytest.raises(NotFoundError):
        await service.attachment(ref)


@pytest.mark.parametrize(
    "mutation", [{"type": "DM"}, {"groupId": "other"}, {"participants": [1, 2]}]
)
async def test_recheck_chat_before_reading_messages(service, client, shared, mutation):
    doc = (await service.messages(CHAT)).items[0].attachments[0]
    client.get_chats.return_value[0].update(mutation)
    with pytest.raises(NotFoundError):
        await service.attachment(doc.id)
    client.get_chat_messages.assert_awaited_once()


async def test_no_conflicting_chat_or_group_attachments(service, client, shared):
    row = client.get_chat_messages.return_value[0]
    row["clubMessage"]["groupId"] = "OTHER"
    row["images"][0]["chatId"] = "OTHER"
    assert not (await service.messages(CHAT)).items[0].attachments


def test_malformed_and_mixed_shapes_are_not_download_targets():
    row = {
        "attachments": [
            None,
            {"url": "file:///private/file.pdf"},
            {"url": "https://[bad"},
            {"url": "https://other.invalid/file.pdf"},
            {"url": PDF, "groupId": "other"},
            {"url": ROOT + "a", "title": "bad/path/Opp\x1bmøte.pdf?sig=private"},
            {"url": ROOT + "b", "type": 2},
            {"url": ROOT + "c", "name": "plan.xlsx"},
        ],
        "images": "bad",
        "media": [{"url": PDF}, {"url": PDF}],
    }
    files = extract_attachments(row, "post", GROUP_ID, "post")
    assert [(f.kind, f.name) for f in files] == [
        ("pdf", "Oppmøte.pdf"),
        ("pdf", "b"),
        ("file", "plan.xlsx"),
        ("pdf", "Kamper høst.PDF"),
    ]


async def test_reject_bad_input_before_spond_calls(service, client):
    for ref in (PDF, "post:x", "chat:../test:0", "comment:" + "a" * 25):
        with pytest.raises(NotFoundError):
            await service.attachment(ref)
    for page in (True, 0, 10001):
        with pytest.raises(SpondAssistantError, match="sidetall"):
            await service.attachment("post:" + "e" * 24, page=page)
        with pytest.raises(ValidationError):
            mcp_server.AttachmentInput(id="abc", page=page)
    client.get_chats.assert_not_called()
    client.get_wall_posts.assert_not_called()


async def test_history_hashes_only_and_detects_changed_files(service, shared, tmp_path):
    service.history = History(tmp_path, "test", service.family)
    assert (await service.changes()).status == "baseline"
    shared["media"].reverse()
    shared["media"][0]["url"] += "?sig=private"
    service.cache.invalidate("posts:")
    assert not (await service.changes()).items
    shared["comments"][0]["children"][0]["image"]["url"] = ROOT + "new.jpg"
    service.cache.invalidate("posts:")
    (edit,) = (await service.changes()).items
    assert edit.fields == ["attachments"]
    shared["media"].append({"url": PDF})
    service.cache.invalidate("posts:")
    (edit,) = (await service.changes()).items
    assert edit.fields == ["attachments"]
    raw = (tmp_path / "changes.json").read_text()
    assert all(s not in raw for s in (ROOT, "new.jpg", "Kamper", "sig=private", "post:"))


@pytest.mark.skipif(not pdf_reader.find_pdftotext(), reason="Poppler is not installed")
async def test_mcp_reads_selected_page_from_refreshed_url(service, shared, client, monkeypatch):
    calls = []

    def handle(request):
        calls.append(str(request.url))
        return httpx.Response(200, content=sample_pdf())

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(handle))
    monkeypatch.setattr(mcp_server, "_service", service)
    _, listing = await mcp_server.mcp.call_tool("get_chat_messages", {"input": {"chat_id": CHAT}})
    doc = listing["items"][0]["attachments"][0]
    assert "secret" not in str(listing) and not calls
    club = client.get_chat_messages.return_value[0]["clubMessage"]
    club["attachments"][0]["media"] = PDF + "?sig=fresh"
    _, result = await mcp_server.mcp.call_tool(
        "get_attachment", {"input": {"id": doc["id"], "page": 2}}
    )
    assert result["text"] == "Oppmøte kl. 17.30"
    assert result["page"] == 2 and not result["truncated"] and not result["warnings"]
    assert result["attachment"] == doc and "sig=" not in str(result)
    assert calls == [PDF + "?sig=fresh"]


@pytest.mark.parametrize("empty", [False, True])
async def test_empty_and_truncated_output(service, shared, monkeypatch, empty):
    shared["attachments"] = [{"media": PDF}]
    (post,) = await service.posts("team-a", timedelta(days=1))
    monkeypatch.setattr(attachment_http, "download", AsyncMock(return_value=b"%PDF-"))
    output = pdf_reader.PDFText("" if empty else "Long text", not empty)
    monkeypatch.setattr(pdf_reader, "extract_pdf", AsyncMock(return_value=output))
    result = await service.attachment(post.attachments[0].id)
    assert result.truncated == (not empty)
    assert ("OCR" if empty else "avkortet") in result.warnings[0]


def test_cli_reads_attachment_as_text_and_json(service, shared, monkeypatch):
    monkeypatch.setattr(cli, "_with_service", lambda action: action(service))
    monkeypatch.setattr(attachment_http, "download", AsyncMock(return_value=b"%PDF-"))
    extract = AsyncMock(return_value=pdf_reader.PDFText("Kl. 14.00\n  Bane 2", False))
    monkeypatch.setattr(pdf_reader, "extract_pdf", extract)
    runner = CliRunner()
    listing = runner.invoke(cli.app, ["messages", CHAT])
    doc = json.loads(listing.stdout)["items"][0]["attachments"][0]
    args = ["attachment", doc["id"], "--page", "2"]
    result = runner.invoke(cli.app, [*args, "--text"])
    assert result.exit_code == 0, result.output
    assert result.stdout == "Kamper høst.PDF · side 2\nKl. 14.00\n  Bane 2\n"
    extract.assert_awaited_once_with(b"%PDF-", 2)
    data = json.loads(runner.invoke(cli.app, args).stdout)
    assert data["attachment"] == doc and "secret" not in str(data)
    assert runner.invoke(cli.app, ["attachment", doc["id"], "--page", "0"]).exit_code == 2
