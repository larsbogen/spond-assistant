"""Construction helpers shared by CLI and MCP front ends."""

from __future__ import annotations

from .api import SafeSpondAPI
from .client import AssistantClient
from .config import Settings, load_settings
from .service import SpondService


def create_service(settings: Settings | None = None) -> SpondService:
    resolved = settings or load_settings()
    client = AssistantClient(username=resolved.username, password=resolved.password)
    api = SafeSpondAPI(
        client,
        timeout=resolved.request_timeout,
        max_retries=resolved.max_retries,
        requests_per_second=resolved.rate_limit_per_second,
    )
    return SpondService(
        api,
        resolved.family,
        read_only=resolved.read_only,
        state_dir=resolved.state_dir,
        account=resolved.username,
        todoist_token=resolved.todoist_token,
        todoist_project=resolved.todoist_project_id,
    )
