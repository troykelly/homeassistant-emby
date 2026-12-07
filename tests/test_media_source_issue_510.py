from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.core import HomeAssistant

from custom_components.embymedia.const import DOMAIN
from custom_components.embymedia.media_source import EmbyMediaSource
from tests.conftest import scope_coordinator_to_user


@pytest.mark.parametrize(("count", "expects_next"), [(100, False), (101, True)])
async def test_container_paging_boundary(
    hass: HomeAssistant,
    mock_config_entry: object,
    mock_server_info: dict[str, str],
    mock_session_coordinator: MagicMock,
    count: int,
    expects_next: bool,
) -> None:
    """Show a Next node only when a full subsequent container page exists."""
    from homeassistant.components.media_source import MediaSourceItem

    scope_coordinator_to_user(mock_session_coordinator)
    mock_config_entry.add_to_hass(hass)
    mock_config_entry.runtime_data = MagicMock(session_coordinator=mock_session_coordinator)
    values = [
        {"Id": f"item-{index}", "Name": f"Item {index}", "Type": "Movie"} for index in range(count)
    ]
    mock_session_coordinator.client.async_get_collection_items = AsyncMock(return_value=values)

    result = await EmbyMediaSource(hass).async_browse_media(
        MediaSourceItem(
            hass,
            DOMAIN,
            f"{mock_server_info['Id']}/collection/collection-1",
            None,
        )
    )

    assert result.children is not None
    next_nodes = [child for child in result.children if child.title == "Next page"]
    assert len(next_nodes) == expects_next
    if expects_next:
        assert next_nodes[0].identifier.endswith("/page/100")
