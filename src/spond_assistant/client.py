"""Adapt the installed Spond library's date format and stateful single-event lookup."""

from __future__ import annotations

from typing import Any, cast
from urllib.parse import quote

from spond.spond import Spond


class AssistantClient(Spond):  # type: ignore[misc]  # SDK ships no py.typed marker
    # Spond 1.2.1 formats every bound as midnight. All bounds are UTC.
    _DT_FORMAT = "%Y-%m-%dT%H:%M:%S.000Z"

    async def get_event(self, uid: str) -> dict[str, Any]:
        # SDK get_event only searches the last group/window loaded into self.events.
        if not self.token:
            await self.login()
        url = f"{self.api_url}sponds/{quote(uid, safe='')}"
        async with self.clientsession.get(
            url, headers={"Authorization": f"Bearer {self.token}"}
        ) as response:
            response.raise_for_status()
            return cast(dict[str, Any], await response.json())
