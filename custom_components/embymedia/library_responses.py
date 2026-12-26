"""Build JSON-compatible library action responses for one verified server profile."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from .library_data import async_library_detail, async_library_page
from .library_metadata import capabilities, chapters, project

if TYPE_CHECKING:
    from collections.abc import Mapping

    from homeassistant.core import HomeAssistant

    from .coordinator import EmbyDataUpdateCoordinator


async def async_library_query(
    hass: HomeAssistant,
    coordinator: EmbyDataUpdateCoordinator,
    user_id: str,
    data: Mapping[str, object],
) -> dict[str, object]:
    """Return one bounded page; action schemas validate identifiers and bounds."""
    view = str(data["view"])
    offset = cast(int, data["offset"])
    limit = cast(int, data["limit"])
    rows, kind, next_offset, supported = await async_library_page(
        coordinator,
        user_id,
        view,
        cast(str | None, data.get("library_id")),
        cast(str | None, data.get("parent_id")),
        cast(str | None, data.get("genre_id")),
        offset,
        limit,
    )
    return {
        "items": [project(hass, coordinator.server_id, row, kind, view) for row in rows],
        "offset": offset,
        "limit": limit,
        "next_offset": next_offset,
        "supported": supported,
    }


async def async_library_item(
    hass: HomeAssistant,
    coordinator: EmbyDataUpdateCoordinator,
    user_id: str,
    data: Mapping[str, object],
) -> dict[str, object]:
    """Return authorized item details without playback session or stream URLs."""
    row, kind = await async_library_detail(
        coordinator, user_id, str(data["library_id"]), str(data["item_id"])
    )
    return {
        "item": project(hass, coordinator.server_id, row, kind, "detail"),
        "chapters": chapters(row),
        "capabilities": capabilities(row, kind),
    }
