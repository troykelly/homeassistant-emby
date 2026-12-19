"""Exercise music bucket and playlist queries through HA's native Media command."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from homeassistant.components.media_player.errors import BrowseError
from homeassistant.core import HomeAssistant

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import (
    CONF_USER_ID,
    DOMAIN,
    EmbyBrowseItem,
    EmbyItemsResponse,
)
from custom_components.embymedia.media_player import EmbyMediaPlayer
from tests.test_browse_pages_597 import _browse_coordinator as _browse_coordinator
from tests.test_browse_recovery_596 import _browse_ws
from tests.test_browse_recovery_596 import coordinator as coordinator
from tests.test_media_source_profile_340 import USER_A, USER_B


@pytest.mark.parametrize(
    ("kind", "item_type", "suffix", "filter_query"),
    [
        ("musicartistletter", "MusicArtist", "/#", {"NameLessThan": ["A"]}),
        ("musicalbumletter", "MusicAlbum", "/#", {"NameLessThan": ["A"]}),
        ("musicplaylists", "Playlist", "", {}),
    ],
)
async def test_native_media_wire_pages(
    hass: HomeAssistant,
    browse_coordinator: MagicMock,
    kind: str,
    item_type: str,
    suffix: str,
    filter_query: dict[str, list[str]],
) -> None:
    """A fixture models the server's sort partition before slicing matching rows."""
    client = EmbyClient("emby.local", 8096, "key")
    browse_coordinator.client.async_get_items.side_effect = client.async_get_items
    rows: list[EmbyBrowseItem] = [
        {"Id": f"id-{i}", "Name": f"Display {i}", "Type": item_type} for i in range(205)
    ]

    async def fetch(method: str, endpoint: str) -> EmbyItemsResponse:
        assert method == "GET"
        url = urlsplit(endpoint)
        query = parse_qs(url.query)
        offset = int(query["StartIndex"][0])
        assert url.path == f"/Users/{USER_A if offset == 0 else USER_B}/Items"
        assert query == {
            "ParentId": ["lib"],
            "IncludeItemTypes": [item_type],
            "Recursive": ["true"],
            "Limit": ["100"],
            "StartIndex": [str(offset)],
            "SortBy": ["SortName"],
            "SortOrder": ["Ascending"],
            **filter_query,
        }
        return {"Items": rows[offset : offset + 100], "TotalRecordCount": len(rows)}

    route = f"/{browse_coordinator.server_id}/{kind}/lib{suffix}"
    with patch.object(client, "_request", new=AsyncMock(side_effect=fetch)) as request:
        for calls, offset in enumerate((0, 100, 200), 1):
            ws = await _browse_ws(hass, route)
            ws.send_error.assert_not_called()
            result = ws.send_result.call_args.args[1]
            children = result["children"]
            count = min(100, 205 - offset)
            assert [child["title"] for child in children[:count]] == [
                f"Display {i}" for i in range(offset, offset + count)
            ]
            assert request.await_count == calls
            nav = children[count:]
            assert [child["title"] for child in nav] == (
                ["Next page"]
                if offset == 0
                else ["Previous page", "Next page"]
                if offset == 100
                else ["Previous page"]
            )
            if offset < 200:
                route = nav[-1]["media_content_id"].removeprefix(f"media-source://{DOMAIN}")
            if offset == 0:
                hass.config_entries.async_update_entry(
                    browse_coordinator.config_entry, data={CONF_USER_ID: USER_B}
                )
    browse_coordinator.get_session.assert_not_called()


@pytest.mark.parametrize("kind", ["musicartistletter", "musicalbumletter", "musicplaylists"])
@pytest.mark.parametrize(
    "response", [{"Items": []}, {"Items": [{"Id": "broken"}]}, {"Items": None}]
)
async def test_music_empty_and_malformed(
    hass: HomeAssistant, browse_coordinator: MagicMock, kind: str, response: dict[str, object]
) -> None:
    """An explicit empty list is valid; malformed responses must be browse errors."""
    client = EmbyClient("emby.local", 8096, "key")
    browse_coordinator.client.async_get_items.side_effect = client.async_get_items
    suffix = "" if kind == "musicplaylists" else "/#"
    route = f"/{browse_coordinator.server_id}/{kind}/lib{suffix}"
    player_route = f"{kind}:lib{suffix.replace('/', ':')}"
    player = EmbyMediaPlayer(browse_coordinator, "fixture-device")
    with patch.object(client, "_request", new=AsyncMock(return_value=response)) as request:
        connection = await _browse_ws(hass, route)
        if response == {"Items": []}:
            connection.send_error.assert_not_called()
            assert connection.send_result.call_args.args[1]["children"] == []
            assert (await player.async_browse_media(media_content_id=player_route)).children == []
        else:
            connection.send_result.assert_not_called()
            assert connection.send_error.call_args.args[1] == "browse_media_failed"
            with pytest.raises(BrowseError):
                await player.async_browse_media(media_content_id=player_route)
        assert request.await_count == 2
