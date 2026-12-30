"""Cross-source behavior, group isolation, CLI and MCP. No network or real family data."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from typer.testing import CliRunner

from conftest import GROUP_ID, MEMBER_ID
from spond_assistant import cli, mcp_server, todoist
from spond_assistant.briefing import render_digest, render_morning
from spond_assistant.config import FamilyConfig, Settings
from spond_assistant.errors import IncompleteResultsError, NotFoundError, ReadOnlyError
from spond_assistant.service import SpondService

NOW = datetime(2026, 12, 30, 8, tzinfo=UTC)
DAY = timedelta(days=1)


def stamp(hours=0):
    return (NOW + timedelta(hours=hours)).isoformat()


def entry(key, age=2, group=GROUP_ID, **fields):
    return {"id": key, "timestamp": stamp(-age), "groupId": group, **fields}


def poll(key="p", age=2, **data):
    return entry(
        key,
        age,
        type="POLL",
        poll={
            "question": "Når passer det?",
            "description": "Husk å svare",
            "behalfOfIds": [MEMBER_ID],
            "expired": False,
            "dueBy": stamp(1),
            "options": [{"text": "Torsdag", "votes": []}, {"text": "Fredag", "votes": ["other"]}],
            **data,
        },
    )


def activity(kind, **data):
    return {"type": kind, "group": {"id": GROUP_ID}, "timestamp": stamp(-1), **data}


@pytest.fixture
def feed(writable_service, client, tmp_path):
    writable_service.clock = lambda: NOW
    writable_service.history.directory = tmp_path
    writable_service.todoist_token = "fake-token"
    client.get_events.return_value = [
        {
            "id": "event",
            "groupId": GROUP_ID,
            "heading": "Trening",
            "startTimestamp": stamp(48),
            "endTimestamp": stamp(49),
            "rsvpDate": stamp(2),
            "responses": {"unansweredIds": [MEMBER_ID]},
        }
    ]
    client.wall_pages["PLAIN"] = [
        entry(
            "plain",
            3,
            title="Ny drakt",
            body="Blå",
            comments=[
                {
                    "id": "c",
                    "timestamp": stamp(-2),
                    "text": "Hvor?",
                    "children": [{"id": "reply", "timestamp": stamp(-1), "text": "Ved hallen"}],
                }
            ],
        )
    ]
    client.wall_pages["POLL"] = [poll()]
    client.get_chats.return_value = [
        entry("group-chat", type="GROUP", newestTimestamp=stamp(-1)),
        entry("dm", type="DM", newestTimestamp=stamp(-1)),
    ]
    client.get_chat_messages.return_value = [
        {"chatId": "group-chat", "timestamp": stamp(-1), "msgNum": 1, "text": "Møt tidlig"}
    ]
    return writable_service


async def test_fetch_once_across_groups_filter_before_caching_and_honor_overrides(feed, client):
    config = feed.family.model_dump()
    config["groups"]["b"] = {"id": "B", "label": "Team B"}
    config["people"]["child-a"].update(group_ids=[GROUP_ID, "B"], member_ids={"B": "other-b"})
    svc = SpondService(feed.api, FamilyConfig.model_validate(config), clock=lambda: NOW)
    client.wall_pages["PLAIN"] += [
        entry("bpost", 1, "B", body="Other"),
        entry("foreign", 1, "X", body="private-foreign"),
        {"id": "missing", "timestamp": stamp(-1), "body": "private-missing"},
        entry("plain", 3, body="Blå"),
    ]
    client.wall_pages["POLL"].append({**poll("bp", behalfOfIds=["other-b"]), "groupId": "B"})
    assert [p.id for p in await svc.posts("team-a", DAY)] == ["p", "plain"]
    assert [p.id for p in await svc.posts("b", DAY)] == ["bpost", "bp"]
    assert client.get_wall_posts.await_count == 2
    assert all("group_id" not in c.kwargs for c in client.get_wall_posts.await_args_list)
    assert "private-" not in str(svc.cache._entries)
    assert (await svc.polls("b")).items[0].poll.pending == ["child-a"]
    for key in ("foreign", "missing"):
        with pytest.raises(NotFoundError):
            await svc.post_comments(key)


@pytest.mark.parametrize(
    "vote", [MEMBER_ID, {"memberId": MEMBER_ID}, {"id": MEMBER_ID}, {"profileId": MEMBER_ID}]
)
async def test_voted_expired_and_unrelated_polls_are_not_actionable(feed, client, vote):
    client.wall_pages["POLL"] = [
        poll("voted", options=[{"text": "Nei", "votes": [vote]}]),
        poll("blank", blankVotes=[vote]),
        poll("expired", expired=True),
        poll("past", dueBy=stamp()),
        poll("other", behalfOfIds=["other"]),
    ]
    client.get_activities.return_value = [
        activity("nag", post={"id": p["id"]}) for p in client.wall_pages["POLL"]
    ]
    assert not (await feed.polls()).items
    assert [n.id for n in (await feed.digest()).needs_response] == ["event"]
    assert [s.source for s in await feed.todoist_suggestions()] == ["rsvp"]


@pytest.mark.parametrize(
    "override",
    [
        {"behalfOfIds": []},
        {"options": [{"text": "Ja", "votes": [42]}]},
        {"options": [{"text": "Ja"}]},
        {"dueBy": "tomorrow"},
        {"blankVotes": "invalid"},
    ],
)
async def test_uncertain_poll_never_assumed_to_be_missing_a_vote(feed, client, override):
    client.wall_pages["POLL"] = [poll(**override)]
    assert (await feed.polls()).items[0].poll.status == "unknown"
    item = next(n for n in (await feed.digest()).needs_response if n.kind == "poll")
    assert item.status == "unknown" and item.person is None
    assert "Sjekk svarstatus" in render_digest(await feed.digest())
    assert [s.source for s in await feed.todoist_suggestions()] == ["rsvp"]


async def test_open_poll_independent_of_post_window_and_clock(feed, client):
    client.wall_pages["PLAIN"] = [entry(str(i), i + 1, body="Nyhet") for i in range(50)]
    client.wall_pages["POLL"] = [poll(age=300)]
    digest = await feed.digest()
    assert not digest.warnings
    assert [n.id for n in digest.needs_response] == ["p", "event"]
    assert all(i.id != "p" for i in digest.items)
    assert len(await feed.posts("team-a", DAY)) == 24
    feed.clock = lambda: NOW + timedelta(hours=1)
    assert not (await feed.polls()).items
    assert client.get_wall_posts.await_count == 2


async def test_recent_reply_on_old_post_deduplication_and_reminders(feed, client, tmp_path):
    client.wall_pages["PLAIN"][0]["timestamp"] = stamp(-300)
    client.get_activities.return_value = [
        activity(
            "post_comment", post={"id": "plain"}, comment={"id": "reply", "text": "Ved hallen"}
        ),
        activity("nag", post={"id": "p"}),
        activity("nag", post={"id": "p"}),
        activity("nag", spond={"id": "event"}),
        activity("nag", post={"id": "old"}),
        activity("update_event", spond={"id": "event", "heading": "Trening"}),
    ]
    digest = await feed.digest()
    assert [n.id for n in digest.needs_response] == ["p", "event", "old"]
    assert all(n.reminded for n in digest.needs_response)
    assert [item.kind for item in digest.items].count("comment") == 2
    assert "Ved hallen" in render_digest(digest)
    assert "Møt tidlig" in render_digest(digest)
    assert "Endret aktivitet" in render_digest(digest)
    assert not list(tmp_path.iterdir())
    thread = await feed.post_comments("plain")
    assert thread.post.comment_count == 2 and thread.comments[1].parent_id == "c"
    assert "comment_digest" not in thread.model_dump_json()
    client.get_chat_messages.assert_awaited_once_with(chat_id="group-chat", limit=10)
    client.change_response.assert_not_called()
    client.send_message.assert_not_called()


async def test_morning_status_reset_and_new_reply_together(feed, client, tmp_path):
    event = client.get_events.return_value[0]
    event["responses"] = {"acceptedIds": [MEMBER_ID]}
    assert (await feed.morning()).changes.status == "baseline"
    event.update(
        startTimestamp=stamp(49), endTimestamp=stamp(50), responses={"unansweredIds": [MEMBER_ID]}
    )
    client.wall_pages["PLAIN"][0]["comments"][0]["children"].append(
        {"id": "new", "text": "Bytt oppmøtested", "timestamp": stamp()}
    )
    feed.cache.clear()
    report = await feed.morning()
    assert [c.kind for c in report.changes.items] == ["response_reset", "changed", "updated_post"]
    assert report.changes.items[-1].fields == ["comments"]
    text = render_morning(report)
    assert text.index("Svar trengs") < text.index("I dag")
    assert "Svar nullstilt · child-a" in text and "Bytt oppmøtested" in text
    assert "Svar innen 30.12. kl. 10.00" in text
    assert MEMBER_ID not in text and GROUP_ID not in text
    assert not (await feed.morning()).changes.items
    snapshot = (tmp_path / "morning.json").read_text()
    for private in (
        "child-a",
        GROUP_ID,
        MEMBER_ID,
        "Bytt oppmøtested",
        "Møt tidlig",
        "Når passer det?",
    ):
        assert private not in snapshot


async def test_capped_feed_other_groups_warns_and_keeps_previous_baseline(feed, client, tmp_path):
    await feed.morning()
    old = (tmp_path / "morning.json").read_bytes()
    client.wall_pages["PLAIN"] = [entry(str(i), 1, "X", body="foreign") for i in range(50)]
    feed.cache.clear()
    with pytest.raises(IncompleteResultsError):
        await feed.posts("team-a", DAY)
    report = await feed.morning()
    assert report.changes.status == "unavailable"
    assert (tmp_path / "morning.json").read_bytes() == old
    assert "50 nyeste" in render_morning(report) and "foreign" not in report.model_dump_json()
    assert report.digest.needs_response[0].kind == "poll"


async def test_optional_failures_keep_other_sources_and_warn(feed, client, tmp_path):
    def wall(*, kind, limit):
        if kind == "POLL":
            raise ValueError("private")
        return client.wall_pages[kind]

    client.get_wall_posts.side_effect = wall
    client.get_chats.side_effect = ValueError("private")
    client.get_activities.side_effect = ValueError("private")
    report = await feed.morning()
    assert report.changes.status == "unavailable" and not (tmp_path / "morning.json").exists()
    assert report.digest.needs_response[0].id == "event"
    assert len(report.digest.warnings) == 3
    assert "private" not in report.model_dump_json()
    assert "Ny drakt" in render_morning(report)
    feed.cache.clear()
    client.get_events.side_effect = ValueError("private")
    text = render_digest(await feed.digest())
    assert "ufullstendig" in text and "Ingen svar venter" not in text


@pytest.mark.parametrize("change", ["voted", "deadline", "options", "expired", "edited"])
async def test_todoist_poll_preview_revalidated_before_writing(feed, client, monkeypatch, change):
    client.wall_pages["POLL"][0]["timestamp"] = stamp(-300)
    create = AsyncMock()
    monkeypatch.setattr(todoist, "create", create)
    task = next(s for s in await feed.todoist_suggestions() if s.source == "poll")
    assert task.due.isoformat() == stamp(1)
    assert "Når passer det?" in task.preview and "Når passer det?" not in task.content
    assert "Møt tidlig" not in str(task)
    data = client.wall_pages["POLL"][0]["poll"]
    if change == "voted":
        data["blankVotes"] = [MEMBER_ID]
    elif change == "deadline":
        data["dueBy"] = stamp(5)
    elif change == "options":
        data["options"][0]["text"] = "Lørdag"
    elif change == "expired":
        data["expired"] = True
    else:
        data["question"] = "Endret?"
    with pytest.raises(NotFoundError):
        await feed.todoist_create(task.key, confirm=True)
    create.assert_not_called()
    client.get_chat_messages.assert_not_called()


async def test_confirmed_poll_suggestion_does_not_vote(feed, client, monkeypatch):
    create = AsyncMock(return_value=todoist.TaskReceipt(task_id="t"))
    monkeypatch.setattr(todoist, "create", create)
    task = next(s for s in await feed.todoist_suggestions() if s.source == "poll")
    feed.read_only = True
    with pytest.raises(ReadOnlyError):
        await feed.todoist_create(task.key, confirm=True)
    feed.read_only = False
    assert (await feed.todoist_create(task.key, confirm=True)).task_id == "t"
    create.assert_awaited_once_with(task, "fake-token")
    client.change_response.assert_not_called()
    client.send_message.assert_not_called()


def test_cli_views(feed, monkeypatch):
    monkeypatch.setattr(cli, "_with_service", lambda action: action(feed))
    runner = CliRunner()
    for command, expected in [
        (["digest", "--text", "--hours", "12"], "Svar trengs"),
        (["polls", "--group", "team-a", "--text"], "Torsdag / Fredag"),
        (["comments", "plain"], "Ved hallen"),
        (["chats"], "group-chat"),
        (["messages", "group-chat"], "Møt tidlig"),
        (["updates"], "warnings"),
    ]:
        result = runner.invoke(cli.app, command)
        assert result.exit_code == 0, result.output
        assert expected in result.output
    assert runner.invoke(cli.app, ["digest", "--hours", "337"]).exit_code != 0
    assert runner.invoke(cli.app, ["messages", "dm"]).exit_code != 0


async def test_mcp_digest_and_read_tools(feed, monkeypatch, client):
    settings = Settings(username="test", password="test", family=feed.family)
    monkeypatch.setattr(mcp_server, "load_settings", lambda: settings)
    monkeypatch.setattr(mcp_server, "configure_logging", lambda _: None)
    monkeypatch.setattr(mcp_server, "create_service", lambda _: feed)
    async with create_connected_server_and_client_session(mcp_server.mcp) as session:
        for tool, args, text in [
            ("get_family_digest", {}, "needs_response"),
            ("polls", {}, "pending"),
            ("get_post_comments", {"post_id": "plain"}, "Ved hallen"),
            ("get_updates", {}, "warnings"),
            ("get_chats", {}, "group-chat"),
            ("get_chat_messages", {"chat_id": "group-chat"}, "Møt tidlig"),
            ("get_posts", {"max_posts": 1}, "Viser 1 av 2"),
        ]:
            result = await session.call_tool(tool, {"input": args} if args else {})
            assert not result.isError and text in json.dumps(
                result.structuredContent, ensure_ascii=False
            )
        assert (await session.call_tool("get_chat_messages", {"input": {"chat_id": "dm"}})).isError
        assert (await session.call_tool("get_family_digest", {"input": {"since_hours": 0}})).isError
    client.change_response.assert_not_called()
    client.send_message.assert_not_called()


async def test_context_for_short_comments_chat_messages_and_notifications(feed, client):
    client.get_chats.return_value[0]["name"] = "Foreldre"
    client.get_activities.return_value = [
        activity("nag", post={"id": "plain"}),
        activity("update_event", spond={"id": "event"}),
    ]
    digest = await feed.digest()
    items = {item.kind: item for item in digest.items}
    assert items["notification"].subject == "Trening"
    assert items["comment"].subject == "Ny drakt"
    assert items["message"].subject == "Foreldre"
    assert "Purring på svar · Ny drakt" in render_digest(digest)


async def test_cross_group_data_is_rejected_without_losing_other_messages(feed, client):
    client.wall_pages["PLAIN"].insert(0, entry("foreign", body="secret1", groupId=GROUP_ID))
    client.wall_pages["PLAIN"][0]["group"] = {"id": "X"}
    client.wall_pages["PLAIN"].insert(
        0, entry("conflict", comments=[{"groupId": "X", "text": "secret2", "timestamp": stamp()}])
    )
    client.wall_pages["POLL"].append(poll("untrusted", groupId="X", question="secret3"))
    report = await feed.morning()
    assert report.digest.warnings and report.changes.status == "unavailable"
    assert "secret" not in report.model_dump_json()
    assert "Ny drakt" in render_morning(report)


async def test_siblings_get_individual_poll_status_and_task_preview(feed, client):
    config = feed.family.model_dump()
    config["people"]["sibling"] = {"member_id": "second", "group_ids": [GROUP_ID]}
    svc = SpondService(feed.api, FamilyConfig.model_validate(config), clock=lambda: NOW)
    client.wall_pages["POLL"] = [
        poll(behalfOfIds=[MEMBER_ID, "second", "not-in-family"], blankVotes=[MEMBER_ID])
    ]
    assert (await svc.polls()).items[0].poll.pending == ["sibling"]
    assert [n.person for n in (await svc.digest()).needs_response if n.kind == "poll"] == [
        "sibling"
    ]
    tasks = [item for item in await svc.todoist_suggestions() if item.source == "poll"]
    assert len(tasks) == 1 and "sibling" in tasks[0].content


async def test_open_poll_cap_is_visible_even_when_last_poll_is_old(feed, client):
    client.wall_pages["POLL"] = [poll(str(i), age=500 + i) for i in range(50)]
    assert "50 nyeste" in (await feed.polls()).warnings[0]
    assert "50 nyeste" in render_digest(await feed.digest())
    assert (await feed.changes()).status == "baseline"


async def test_wall_failure_does_not_hide_a_reset_or_advance_history(feed, client, tmp_path):
    event = client.get_events.return_value[0]
    event["responses"] = {"declinedIds": [MEMBER_ID]}
    await feed.morning()
    previous = (tmp_path / "morning.json").read_bytes()
    event["responses"] = {"unansweredIds": [MEMBER_ID]}
    client.get_wall_posts.side_effect = ValueError("private")
    feed.cache.clear()
    report = await feed.morning()
    assert report.changes.status == "unavailable"
    assert [c.kind for c in report.changes.items] == ["response_reset"]
    assert "Svar nullstilt" in render_morning(report)
    assert (tmp_path / "morning.json").read_bytes() == previous
