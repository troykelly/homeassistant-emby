"""Tests for issue #453: entity search uses the same type mapping as media-source search.

Acceptance criteria:
1. EmbyMediaPlayer.async_search_media maps media_content_type and media_filter_classes
   with the same table that media-source search uses (one shared mapping).
2. A music-only query sends IncludeItemTypes for the music types only, and a movie
   returned by Emby is dropped on the entity path too.
3. Contradictory filters (music content type with a movie class) match nothing and do
   not call Emby.
4. An unmappable filter gives no filter, so no result is lost.
5. For the same query, the entity path and the media-source path send the same
   IncludeItemTypes.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.media_player import MediaClass, MediaType
from homeassistant.components.media_player.browse_media import (
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.components.media_source import MediaSourceItem
from homeassistant.core import HomeAssistant

from custom_components.embymedia.const import CONF_USER_ID, DOMAIN
from custom_components.embymedia.media_player import EmbyMediaPlayer
from custom_components.embymedia.media_source import EmbyMediaSource
from tests.ha_test_support import MockConfigEntry

USER_ID = "user-123"
SERVER_A = "server-a"
MUSIC_TYPES = "Audio,MusicAlbum,MusicArtist"


@pytest.fixture
def mock_coordinator(hass: HomeAssistant) -> MagicMock:
    """Create a mock coordinator (same shape as test_media_player.py)."""
    coordinator = MagicMock()
    coordinator.server_id = "server-123"
    coordinator.server_name = "My Emby Server"
    coordinator.last_update_success = True
    coordinator.data = {}
    coordinator.get_session = MagicMock(return_value=None)
    coordinator.async_add_listener = MagicMock(return_value=MagicMock())
    return coordinator


def _make_player(mock_coordinator: MagicMock, items: list[dict[str, str]]) -> EmbyMediaPlayer:
    """Build a player whose coordinator returns the given Emby search items."""
    session = MagicMock()
    session.device_id = "device-123"
    session.device_name = "Test Device"
    session.client_name = "Test Client"
    session.app_version = "1.0"
    session.is_playing = False
    session.supports_remote_control = True
    session.supported_commands = []
    session.play_state = None
    session.user_id = USER_ID
    session.now_playing = None
    mock_coordinator.get_session.return_value = session

    mock_coordinator.client.async_search_items = AsyncMock(return_value=items)
    mock_coordinator.get_image_url = MagicMock(return_value="http://emby/image")
    mock_coordinator.config_entry = MagicMock(data={CONF_USER_ID: USER_ID}, options={})
    mock_coordinator.client.async_get_users = AsyncMock(
        return_value=[{"Id": USER_ID, "Name": "Test"}]
    )
    return EmbyMediaPlayer(mock_coordinator, "device-123")


def _make_source_client(hass: HomeAssistant, hits: list[dict[str, str]]) -> MagicMock:
    """Build a media-source coordinator stub whose Emby search returns hits."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"Emby {SERVER_A}",
        data={
            "host": "emby.local",
            "port": 8096,
            "ssl": False,
            "api_key": "test-api-key-12345",
            "verify_ssl": True,
            CONF_USER_ID: USER_ID,
        },
        unique_id=SERVER_A,
        version=1,
    )
    entry.add_to_hass(hass)
    client = MagicMock()
    client.async_get_users = AsyncMock(return_value=[{"Id": USER_ID, "Name": "Test"}])
    client.async_search_items = AsyncMock(return_value=hits)
    coordinator = MagicMock()
    coordinator.server_id = SERVER_A
    coordinator.server_name = f"Server {SERVER_A}"
    coordinator.client = client
    coordinator.config_entry = entry
    coordinator.get_image_url = MagicMock(return_value="http://emby/image")
    entry.runtime_data = MagicMock(session_coordinator=coordinator)
    return client


def _include_types(mock_coordinator: MagicMock) -> str | None:
    """Return the IncludeItemTypes value of the last Emby search call."""
    call = mock_coordinator.client.async_search_items.call_args
    value: str | None = call.kwargs.get("include_item_types")
    return value


class TestEntitySearchTypeMapping:
    """The entity search applies the shared media-type mapping (issue #453)."""

    @pytest.mark.asyncio
    async def test_music_only_query_sends_music_types_only(
        self,
        hass: HomeAssistant,
        mock_coordinator: MagicMock,
    ) -> None:
        """A music query sends the music IncludeItemTypes and never a movie type.

        Regression guard, not fail-first: the pre-#453 entity code already sent this
        value, so this test passes on the old code. It pins the behaviour that must
        survive the shared-mapping change.
        """
        player = _make_player(mock_coordinator, items=[])

        await player.async_search_media(
            SearchMediaQuery(search_query="Dark", media_content_type=MediaType.MUSIC)
        )

        assert _include_types(mock_coordinator) == MUSIC_TYPES

    @pytest.mark.asyncio
    async def test_music_only_query_drops_returned_movie(
        self,
        hass: HomeAssistant,
        mock_coordinator: MagicMock,
    ) -> None:
        """A movie Emby returns for a music-only query is not in the entity results."""
        items = [
            {"Id": "movie-1", "Name": "Dark Knight", "Type": "Movie", "ImageTags": {}},
            {"Id": "track-1", "Name": "Dark Side", "Type": "Audio", "ImageTags": {}},
        ]
        player = _make_player(mock_coordinator, items=items)

        result = await player.async_search_media(
            SearchMediaQuery(search_query="Dark", media_content_type=MediaType.MUSIC)
        )

        assert isinstance(result, SearchMedia)
        assert [item.title for item in result.result] == ["Dark Side"]

    @pytest.mark.asyncio
    async def test_contradictory_filters_match_nothing_without_calling_emby(
        self,
        hass: HomeAssistant,
        mock_coordinator: MagicMock,
    ) -> None:
        """Music content type with a movie class matches nothing and skips Emby."""
        player = _make_player(mock_coordinator, items=[{"Id": "x", "Type": "Movie"}])

        result = await player.async_search_media(
            SearchMediaQuery(
                search_query="Dark",
                media_content_type=MediaType.MUSIC,
                media_filter_classes=[MediaClass.MOVIE],
            )
        )

        assert result.result == []
        mock_coordinator.client.async_get_users.assert_not_called()
        mock_coordinator.client.async_search_items.assert_not_called()

    @pytest.mark.asyncio
    async def test_filter_class_narrows_entity_search(
        self,
        hass: HomeAssistant,
        mock_coordinator: MagicMock,
    ) -> None:
        """A mappable media filter class sends its Emby item types."""
        player = _make_player(mock_coordinator, items=[])

        await player.async_search_media(
            SearchMediaQuery(search_query="Dark", media_filter_classes=[MediaClass.MOVIE])
        )

        assert _include_types(mock_coordinator) == "Movie"

    @pytest.mark.asyncio
    async def test_unmappable_filter_gives_no_filter(
        self,
        hass: HomeAssistant,
        mock_coordinator: MagicMock,
    ) -> None:
        """A content type with no Emby equivalent sends no IncludeItemTypes filter.

        Regression guard, not fail-first: the pre-#453 entity code also sent no
        filter for an unmapped type, so this test passes on the old code. It pins the
        "unmappable means no filter" rule for the shared table.
        """
        player = _make_player(mock_coordinator, items=[])

        await player.async_search_media(
            SearchMediaQuery(search_query="Dark", media_content_type=MediaType.IMAGE)
        )

        assert _include_types(mock_coordinator) is None

    @pytest.mark.asyncio
    async def test_video_content_type_uses_shared_mapping(
        self,
        hass: HomeAssistant,
        mock_coordinator: MagicMock,
    ) -> None:
        """Video sends the shared Emby video types, the same table media-source uses."""
        player = _make_player(mock_coordinator, items=[])
        await player.async_search_media(
            SearchMediaQuery(search_query="Dark", media_content_type=MediaType.VIDEO)
        )

        assert _include_types(mock_coordinator) == "Episode,Movie,MusicVideo,Series,Video"


PARITY_QUERIES: list[SearchMediaQuery] = [
    SearchMediaQuery(search_query=""),
    SearchMediaQuery(search_query=" \t\n"),
    SearchMediaQuery(search_query="Dark", media_content_type=MediaType.MUSIC),
    SearchMediaQuery(search_query="Dark", media_content_type=MediaType.MOVIE),
    SearchMediaQuery(search_query="Dark", media_content_type=MediaType.VIDEO),
    SearchMediaQuery(search_query="Dark", media_content_type=MediaType.TVSHOW),
    SearchMediaQuery(search_query="Dark", media_filter_classes=[MediaClass.MOVIE]),
    SearchMediaQuery(
        search_query="Dark",
        media_content_type=MediaType.MUSIC,
        media_filter_classes=[MediaClass.MOVIE],
    ),
    SearchMediaQuery(search_query="Dark"),
]


class TestEntityAndMediaSourceParity:
    """AC5: the entity and media-source paths send the same IncludeItemTypes."""

    @pytest.mark.parametrize("query", PARITY_QUERIES)
    @pytest.mark.asyncio
    async def test_entity_and_media_source_send_same_include_item_types(
        self,
        hass: HomeAssistant,
        mock_coordinator: MagicMock,
        query: SearchMediaQuery,
    ) -> None:
        """The same query gives the same IncludeItemTypes on both paths.

        A contradictory query returns before Emby is called on both paths, so the
        test compares whether Emby was called as well as the types sent.
        """
        player = _make_player(mock_coordinator, items=[])
        await player.async_search_media(query)
        entity_search = mock_coordinator.client.async_search_items
        entity_sent = entity_search.await_count > 0
        entity_types = _include_types(mock_coordinator) if entity_sent else None

        source_client = _make_source_client(hass, hits=[])
        await EmbyMediaSource(hass).async_search_media(
            MediaSourceItem(hass, DOMAIN, SERVER_A, None), query
        )
        source_search = source_client.async_search_items
        source_sent = source_search.await_count > 0
        source_types = source_search.call_args.kwargs["include_item_types"] if source_sent else None

        assert entity_sent == source_sent
        assert entity_types == source_types
        if not source_sent:
            source_client.async_get_users.assert_not_called()
            mock_coordinator.client.async_get_users.assert_not_called()
