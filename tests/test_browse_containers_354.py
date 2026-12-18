"""Tests for issue #354: playlists and collections open from the media source.

Every test drives the public browse path (EmbyMediaSource.async_browse_media)
against a mocked Emby client. Playlists and collections must be expandable
containers that list their own children (playlist items for a playlist,
collection items for a collection). An empty container shows no child tiles,
and every child carries accurate playable, expandable and MIME hints.

Acceptance criteria:
1. Navigating from a root view into a playlist or a collection and selecting
   a child works, for both empty and non-empty containers.
2. Playable, expandable and MIME hints stay accurate for mixed media, and no
   dead tiles (neither playable nor expandable) are shown.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.media_player.errors import BrowseError
from homeassistant.components.media_source import BrowseMediaSource, MediaSourceItem
from homeassistant.core import HomeAssistant

from custom_components.embymedia.browse import can_expand_emby_type, can_play_emby_type
from custom_components.embymedia.const import CONF_USER_ID, DOMAIN, EmbyBrowseItem
from custom_components.embymedia.media_source import BROWSE_PAGE_SIZE, EmbyMediaSource
from tests.ha_test_support import MockConfigEntry

SERVER_ID = "test-server-id-354"
USER_ID = "user-354"
PLAYLIST_ID = "pl-1"
COLLECTION_ID = "col-1"

MIXED_PLAYLIST_ITEMS: list[EmbyBrowseItem] = [
    {"Id": "a-1", "Name": "Song", "Type": "Audio"},
    {"Id": "m-1", "Name": "Film", "Type": "Movie"},
    {"Id": "v-1", "Name": "Clip", "Type": "MusicVideo"},
]

MIXED_COLLECTION_ITEMS: list[EmbyBrowseItem] = [
    {"Id": "m-2", "Name": "Sequel", "Type": "Movie"},
    {"Id": "s-1", "Name": "Show", "Type": "Series"},
]


def _make_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Create a user-scoped config entry (issue #340)."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Test Emby Server",
        options={},
        data={
            "host": "emby.local",
            "port": 8096,
            "ssl": False,
            "api_key": "test-api-key-12345",
            "verify_ssl": True,
            CONF_USER_ID: USER_ID,
        },
        unique_id=SERVER_ID,
        version=1,
    )
    entry.add_to_hass(hass)
    return entry


def _make_coordinator(
    entry: MockConfigEntry,
    *,
    playlist_items: list[EmbyBrowseItem] | None = None,
    collection_items: list[EmbyBrowseItem] | None = None,
) -> MagicMock:
    """Build a coordinator whose client serves playlist and collection items."""
    client = MagicMock()
    client.async_get_users = AsyncMock(
        return_value=[{"Id": USER_ID, "Name": "Alice", "Policy": {"IsDisabled": False}}]
    )
    client.async_get_items = AsyncMock(return_value={"Items": [], "TotalRecordCount": 0})
    client.async_get_playlist_items = AsyncMock(return_value=playlist_items or [])
    client.async_get_collection_items = AsyncMock(return_value=collection_items or [])

    coordinator = MagicMock()
    coordinator.server_id = SERVER_ID
    coordinator.server_name = "Test Emby Server"
    coordinator.client = client
    coordinator.config_entry = entry
    coordinator.data = {}
    coordinator.get_image_url = MagicMock(return_value="http://emby.local/image.jpg")
    entry.runtime_data = MagicMock(session_coordinator=coordinator)
    return coordinator


async def _browse(hass: HomeAssistant, identifier: str) -> list[BrowseMediaSource]:
    """Browse one identifier through the public media source; return its children."""
    media_source = EmbyMediaSource(hass)
    result = await media_source.async_browse_media(MediaSourceItem(hass, DOMAIN, identifier, None))
    assert result.children is not None
    return list(result.children)


def _by_title(children: list[BrowseMediaSource]) -> dict[str, BrowseMediaSource]:
    """Index browse children by their title."""
    return {child.title: child for child in children}


class TestNavigateIntoPlaylist354:
    """Acceptance 1: a playlist opens and lists its own items."""

    @pytest.mark.asyncio
    async def test_navigate_into_playlist_returns_its_items(self, hass: HomeAssistant) -> None:
        """A playlist identifier returns that playlist's items, not a folder listing."""
        coordinator = _make_coordinator(_make_entry(hass), playlist_items=MIXED_PLAYLIST_ITEMS)

        children = await _browse(hass, f"{SERVER_ID}/playlist/{PLAYLIST_ID}")

        coordinator.client.async_get_playlist_items.assert_awaited_once_with(
            USER_ID, PLAYLIST_ID, start_index=0, limit=BROWSE_PAGE_SIZE + 1
        )
        assert [child.title for child in children] == ["Song", "Film", "Clip"]

    @pytest.mark.asyncio
    async def test_selecting_a_playlist_child_uses_its_own_identifier(
        self, hass: HomeAssistant
    ) -> None:
        """Each child keeps its own content type so it can be resolved and played."""
        _make_coordinator(_make_entry(hass), playlist_items=MIXED_PLAYLIST_ITEMS)

        children = await _browse(hass, f"{SERVER_ID}/playlist/{PLAYLIST_ID}")

        assert [child.identifier for child in children] == [
            f"{SERVER_ID}/audio/a-1",
            f"{SERVER_ID}/movie/m-1",
            f"{SERVER_ID}/musicvideo/v-1",
        ]

    @pytest.mark.asyncio
    async def test_empty_playlist_has_no_child_tiles(self, hass: HomeAssistant) -> None:
        """An empty playlist lists no children rather than a dead tile."""
        coordinator = _make_coordinator(_make_entry(hass), playlist_items=[])

        children = await _browse(hass, f"{SERVER_ID}/playlist/{PLAYLIST_ID}")

        coordinator.client.async_get_playlist_items.assert_awaited_once_with(
            USER_ID, PLAYLIST_ID, start_index=0, limit=BROWSE_PAGE_SIZE + 1
        )
        assert children == []


class TestNavigateIntoCollection354:
    """Acceptance 1: a collection (BoxSet) opens and lists its own items."""

    @pytest.mark.asyncio
    async def test_navigate_into_collection_returns_its_items(self, hass: HomeAssistant) -> None:
        """A collection identifier returns that collection's items."""
        coordinator = _make_coordinator(_make_entry(hass), collection_items=MIXED_COLLECTION_ITEMS)

        children = await _browse(hass, f"{SERVER_ID}/collection/{COLLECTION_ID}")

        coordinator.client.async_get_collection_items.assert_awaited_once_with(
            USER_ID, COLLECTION_ID, start_index=0, limit=BROWSE_PAGE_SIZE + 1
        )
        assert [child.title for child in children] == ["Sequel", "Show"]

    @pytest.mark.asyncio
    async def test_navigate_into_boxset_identifier_returns_its_items(
        self, hass: HomeAssistant
    ) -> None:
        """A BoxSet tile that uses the boxset content type also lists its items."""
        coordinator = _make_coordinator(_make_entry(hass), collection_items=MIXED_COLLECTION_ITEMS)

        children = await _browse(hass, f"{SERVER_ID}/boxset/{COLLECTION_ID}")

        coordinator.client.async_get_collection_items.assert_awaited_once_with(
            USER_ID, COLLECTION_ID, start_index=0, limit=BROWSE_PAGE_SIZE + 1
        )
        assert [child.title for child in children] == ["Sequel", "Show"]

    @pytest.mark.asyncio
    async def test_empty_collection_has_no_child_tiles(self, hass: HomeAssistant) -> None:
        """An empty collection lists no children rather than a dead tile."""
        coordinator = _make_coordinator(_make_entry(hass), collection_items=[])

        children = await _browse(hass, f"{SERVER_ID}/collection/{COLLECTION_ID}")

        coordinator.client.async_get_collection_items.assert_awaited_once_with(
            USER_ID, COLLECTION_ID, start_index=0, limit=BROWSE_PAGE_SIZE + 1
        )
        assert children == []


class TestContainerLookupFailure354:
    """A failed container lookup shows no dead child tiles and does not raise."""

    @pytest.mark.asyncio
    async def test_failed_playlist_lookup_raises_browse_error(self, hass: HomeAssistant) -> None:
        """Report the failed request instead of an empty container."""
        from custom_components.embymedia.exceptions import EmbyConnectionError

        coordinator = _make_coordinator(_make_entry(hass))
        coordinator.client.async_get_playlist_items = AsyncMock(
            side_effect=EmbyConnectionError("boom")
        )

        with pytest.raises(BrowseError, match="Could not browse Emby media"):
            await _browse(hass, f"{SERVER_ID}/playlist/{PLAYLIST_ID}")

    @pytest.mark.asyncio
    async def test_failed_collection_lookup_raises_browse_error(self, hass: HomeAssistant) -> None:
        """Report the failed request instead of an empty container."""
        from custom_components.embymedia.exceptions import EmbyConnectionError

        coordinator = _make_coordinator(_make_entry(hass))
        coordinator.client.async_get_collection_items = AsyncMock(
            side_effect=EmbyConnectionError("boom")
        )

        with pytest.raises(BrowseError, match="Could not browse Emby media"):
            await _browse(hass, f"{SERVER_ID}/collection/{COLLECTION_ID}")


class TestMixedMediaFlags354:
    """Acceptance 2: per-child playable, expandable and MIME hints are accurate."""

    @pytest.mark.asyncio
    async def test_mixed_playlist_children_flags_and_mime(self, hass: HomeAssistant) -> None:
        """Each child in a mixed playlist carries its own playable and MIME hint."""
        _make_coordinator(_make_entry(hass), playlist_items=MIXED_PLAYLIST_ITEMS)

        by_title = _by_title(await _browse(hass, f"{SERVER_ID}/playlist/{PLAYLIST_ID}"))

        audio = by_title["Song"]
        assert (audio.can_play, audio.can_expand) == (True, False)
        assert audio.media_content_type == "audio/"

        movie = by_title["Film"]
        assert (movie.can_play, movie.can_expand) == (True, False)
        assert movie.media_content_type == "video/"

        clip = by_title["Clip"]
        assert (clip.can_play, clip.can_expand) == (True, False)
        assert clip.media_content_type == "video/"

    @pytest.mark.asyncio
    async def test_mixed_collection_children_flags(self, hass: HomeAssistant) -> None:
        """A collection holding a movie and a series: movie plays, series expands."""
        _make_coordinator(_make_entry(hass), collection_items=MIXED_COLLECTION_ITEMS)

        by_title = _by_title(await _browse(hass, f"{SERVER_ID}/collection/{COLLECTION_ID}"))

        movie = by_title["Sequel"]
        assert (movie.can_play, movie.can_expand) == (True, False)
        series = by_title["Show"]
        assert (series.can_play, series.can_expand) == (False, True)

    @pytest.mark.asyncio
    async def test_no_dead_child_tiles_in_mixed_containers(self, hass: HomeAssistant) -> None:
        """Every child is either playable or expandable; none is a dead tile."""
        _make_coordinator(
            _make_entry(hass),
            playlist_items=MIXED_PLAYLIST_ITEMS,
            collection_items=MIXED_COLLECTION_ITEMS,
        )

        children = await _browse(hass, f"{SERVER_ID}/playlist/{PLAYLIST_ID}")
        children += await _browse(hass, f"{SERVER_ID}/collection/{COLLECTION_ID}")

        for child in children:
            assert child.can_play or child.can_expand, child.title

    @pytest.mark.asyncio
    async def test_playlist_and_collection_tiles_are_expandable_not_playable(
        self, hass: HomeAssistant
    ) -> None:
        """A playlist or collection tile in a listing opens; it is not played directly."""
        coordinator = _make_coordinator(_make_entry(hass))
        media_source = EmbyMediaSource(hass)

        playlist = media_source._item_to_browse_media_source(
            coordinator, {"Id": PLAYLIST_ID, "Name": "P", "Type": "Playlist"}
        )
        collection = media_source._item_to_browse_media_source(
            coordinator, {"Id": COLLECTION_ID, "Name": "C", "Type": "BoxSet"}
        )

        assert (playlist.can_expand, playlist.can_play) == (True, False)
        assert (collection.can_expand, collection.can_play) == (True, False)


class TestSharedTypeMapping354:
    """The media source and the shared browse mapping agree on every type."""

    @pytest.mark.parametrize(
        "emby_type",
        [
            "Movie",
            "Episode",
            "Audio",
            "MusicVideo",
            "TvChannel",
            "Series",
            "Season",
            "MusicAlbum",
            "MusicArtist",
            "Playlist",
            "BoxSet",
            "CollectionFolder",
            "Folder",
            "Unknown",
        ],
    )
    def test_media_source_flags_agree_with_shared_mapping(
        self, hass: HomeAssistant, emby_type: str
    ) -> None:
        """A node's expandable flag comes from the shared browse mapping."""
        coordinator = _make_coordinator(_make_entry(hass))
        media_source = EmbyMediaSource(hass)

        node = media_source._item_to_browse_media_source(
            coordinator, {"Id": "x", "Name": "X", "Type": emby_type}
        )

        assert node.can_expand is can_expand_emby_type(emby_type)
        # Playable only when the shared mapping says so and it is not a container.
        assert node.can_play is (
            can_play_emby_type(emby_type) and not can_expand_emby_type(emby_type)
        )
