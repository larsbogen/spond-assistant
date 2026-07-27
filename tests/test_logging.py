from __future__ import annotations

import json
import logging

from spond_assistant.logging import JsonFormatter


def test_structured_logging_uses_allowlist_only() -> None:
    record = logging.LogRecord(
        "test",
        logging.INFO,
        __file__,
        1,
        "spond_api_call",
        (),
        None,
    )
    record.operation = "events"
    record.status = "ok"
    record.count = 3
    record.member_id = "MEMBER_PRIVATE"
    record.person = "CHILD_PRIVATE"
    record.message_text = "MESSAGE_PRIVATE"
    payload = json.loads(JsonFormatter().format(record))
    assert payload["operation"] == "events"
    assert payload["count"] == 3
    rendered = json.dumps(payload)
    for sensitive in ("MEMBER_PRIVATE", "CHILD_PRIVATE", "MESSAGE_PRIVATE"):
        assert sensitive not in rendered


def test_log_formatter_ignores_interpolation_arguments() -> None:
    record = logging.LogRecord(
        "test",
        logging.ERROR,
        __file__,
        1,
        "safe_event",
        ("SECRET_CREDENTIAL",),
        None,
    )
    assert "SECRET_CREDENTIAL" not in JsonFormatter().format(record)
