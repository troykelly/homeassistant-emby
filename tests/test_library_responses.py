"""Device response contracts for library and audiobook clients."""

from unittest.mock import MagicMock, patch

from custom_components.embymedia import library_responses as r


async def test_actions() -> None:
    hass = MagicMock()
    coordinator = MagicMock(server_id="server")
    row = {
        "Id": "t",
        "Name": "Track",
        "Type": "Audio",
        "Narrator": "Voice",
        "RunTimeTicks": 100000000,
        "Chapters": [{"StartPositionTicks": 0}],
        "Path": "private",
    }
    with patch.object(
        r, "async_library_page", return_value=([row], "audiobooks", 20, True)
    ) as query:
        result = await r.async_library_query(
            hass,
            coordinator,
            "profile",
            {"view": "children", "library_id": "l", "parent_id": "p", "offset": 10, "limit": 10},
        )
        query.assert_awaited_once_with(coordinator, "profile", "children", "l", "p", None, 10, 10)
        assert result == {
            "items": [
                {
                    "id": "t",
                    "title": "Track",
                    "type": "audio",
                    "narrator": "Voice",
                    "artwork": {},
                    "collection_type": "audiobooks",
                    "duration_seconds": 10,
                    "position_seconds": 0,
                    "played": False,
                    "playable": True,
                    "container": False,
                }
            ],
            "offset": 10,
            "limit": 10,
            "next_offset": 20,
            "supported": True,
        }
    with patch.object(r, "async_library_detail", return_value=(row, "audiobooks")) as detail:
        result = await r.async_library_item(
            hass, coordinator, "profile", {"library_id": "l", "item_id": "t"}
        )
        detail.assert_awaited_once_with(coordinator, "profile", "l", "t")
        assert result["capabilities"] == {
            "start": True,
            "chapter": True,
            "resume": False,
            "seek": False,
            "speed": False,
            "bookmark": False,
        }
        assert result["chapters"] == [{"index": 0, "title": "Chapter 1", "start_seconds": 0}]
        assert "private" not in str(result)
