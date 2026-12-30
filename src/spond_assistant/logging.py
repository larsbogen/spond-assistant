"""JSON structured logging with an intentionally tiny field allowlist."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

_ALLOWED_EXTRA = {
    "attempt",
    "count",
    "duration_ms",
    "operation",
    "status",
    "transport",
}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname.lower(),
            "event": record.msg if isinstance(record.msg, str) else "application_event",
        }
        for key in _ALLOWED_EXTRA:
            value = getattr(record, key, None)
            if isinstance(value, (str, int, float, bool)):
                payload[key] = value
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())
    for noisy in ("aiohttp", "httpcore", "httpx", "mcp", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
