"""Construction helpers shared by CLI and MCP front ends."""

from __future__ import annotations

from spond.spond import Spond

from .api import SafeSpondAPI
from .config import Settings, load_settings
from .service import SpondService


def create_service(settings: Settings | None = None) -> SpondService:
    resolved = settings or load_settings()
    client = Spond(username=resolved.username, password=resolved.password)
    api = SafeSpondAPI(
        client,
        timeout=resolved.request_timeout,
        max_retries=resolved.max_retries,
        requests_per_second=resolved.rate_limit_per_second,
    )
    return SpondService(api, resolved.family, read_only=resolved.read_only)
