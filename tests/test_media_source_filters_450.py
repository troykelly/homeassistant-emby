"""Tests for issue #450: apply media-type filters to media-source search.

Acceptance criteria:
1. A query with media_content_type for music returns only music-type items; the
   Emby request carries IncludeItemTypes for the music types only. A movie-only
   query returns no music.
2. media_filter_classes, when set, maps to the matching Emby item types. An
   unmappable or empty filter does not silently drop results: no filter means
   all supported types, as before.
3. Types the caller did not ask for are never returned. Identifiers and the
   #353 configured-user scoping and server_id resolution are unchanged.

HA contract (pinned HA 2026.2.3 and installed 2026.12.0 agree):
- SearchMediaQuery fields: media_content_type, media_filter_classes
  (homeassistant/components/media_player/browse_media.py:187-193 in 2026.2.3).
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
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.embymedia.const import CONF_USER_ID, DOMAIN
from custom_components.embymedia.media_source import EmbyMediaSource

SERVER_A = "server-a"
USER_A = "user-a"
TERM = "Dark"
MUSIC_TYPES = "Audio,MusicAlbum,MusicArtist"


def _make_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Create and register a config entry for server A with a configured user."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"Emby {SERVER_A}",
        data={
            "host": "emby.local",
            "port": 8096,
            "ssl": False,
            "api_key": "test-api-key-12345",
            "verify_ssl": True,
            CONF_USER_ID: USER_A,
        },
        unique_id=SERVER_A,
        version=1,
    )
    entry.add_to_hass(hass)
    return entry


def _make_client(hass: HomeAssistant, hits: list[dict[str, str]]) -> MagicMock:
    """Coordinator stub whose Emby search returns every hit, ignoring type filters.

    Returning all hits regardless of IncludeItemTypes proves that the integration
    itself never returns a type the caller excluded.
    """
    entry = _make_entry(hass)
    client = MagicMock()
    client.async_get_users = AsyncMock(return_value=[{"Id": USER_A, "Name": "Alice"}])
    client.async_search_items = AsyncMock(return_value=hits)
    coordinator = MagicMock()
    coordinator.server_id = SERVER_A
    coordinator.server_name = f"Server {SERVER_A}"
    coordinator.client = client
    coordinator.config_entry = entry
    coordinator.get_image_url = MagicMock(return_value="http://emby/image")
    entry.runtime_data = MagicMock(session_coordinator=coordinator)
    return client


def _mixed_hits() -> list[dict[str, str]]:
    """Hits of several Emby types that share one search term."""
    return [
        {"Id": "movie-1", "Name": "Dark Movie", "Type": "Movie"},
        {"Id": "album-1", "Name": "Dark Album", "Type": "MusicAlbum"},
        {"Id": "artist-1", "Name": "Dark Artist", "Type": "MusicArtist"},
        {"Id": "track-1", "Name": "Dark Track", "Type": "Audio"},
        {"Id": "series-1", "Name": "Dark Series", "Type": "Series"},
    ]


async def _search(
    hass: HomeAssistant,
    query: SearchMediaQuery,
    hits: list[dict[str, str]] | None = None,
) -> tuple[SearchMedia, MagicMock]:
    """Run async_search_media against server A and return the result and client."""
    client = _make_client(hass, _mixed_hits() if hits is None else hits)
    media_source = EmbyMediaSource(hass)
    result = await media_source.async_search_media(
        MediaSourceItem(hass, DOMAIN, SERVER_A, None), query
    )
    return result, client


def _sent_types(client: MagicMock) -> str | None:
    """The IncludeItemTypes value the single Emby search request was sent with."""
    client.async_search_items.assert_awaited_once()
    value: str | None = client.async_search_items.call_args.kwargs["include_item_types"]
    return value


def _result_types(result: SearchMedia) -> set[str]:
    """The item types of the returned hits, read from the identifier path."""
    return {(hit.identifier or "").split("/")[1] for hit in result.result}


class TestMediaContentTypeFilter:
    """AC1: media_content_type maps onto IncludeItemTypes and limits results."""

    @pytest.mark.asyncio
    async def test_music_only_query_sends_music_types_and_returns_no_movies(
        self, hass: HomeAssistant
    ) -> None:
        """A music-only query sends the music types and never returns a movie."""
        result, client = await _search(
            hass,
            SearchMediaQuery(search_query=TERM, media_content_type=MediaType.MUSIC),
        )

        assert _sent_types(client) == MUSIC_TYPES
        assert "movie" not in _result_types(result)
        assert "series" not in _result_types(result)
        assert _result_types(result) == {"musicalbum", "musicartist", "audio"}

    @pytest.mark.asyncio
    async def test_movie_only_query_sends_movie_type_and_returns_no_music(
        self, hass: HomeAssistant
    ) -> None:
        """A movie-only query sends only Movie and returns no music."""
        result, client = await _search(
            hass,
            SearchMediaQuery(search_query=TERM, media_content_type=MediaType.MOVIE),
        )

        assert _sent_types(client) == "Movie"
        assert _result_types(result) == {"movie"}

    @pytest.mark.asyncio
    async def test_tvshow_query_sends_series_and_episode(self, hass: HomeAssistant) -> None:
        """A TV show query sends the Series and Episode types, not music."""
        result, client = await _search(
            hass,
            SearchMediaQuery(search_query=TERM, media_content_type=MediaType.TVSHOW),
        )

        assert _sent_types(client) == "Episode,Series"
        assert _result_types(result) == {"series"}

    @pytest.mark.asyncio
    async def test_video_query_sends_all_video_types_including_music_video(
        self, hass: HomeAssistant
    ) -> None:
        """A generic video query sends every video type, so music videos are not dropped."""
        result, client = await _search(
            hass,
            SearchMediaQuery(search_query=TERM, media_content_type=MediaType.VIDEO),
            hits=[*_mixed_hits(), {"Id": "mv-1", "Name": "Dark Video", "Type": "MusicVideo"}],
        )

        assert _sent_types(client) == "Episode,Movie,MusicVideo,Series,Video"
        assert "musicvideo" in _result_types(result)
        assert _result_types(result) == {"movie", "series", "musicvideo"}

    @pytest.mark.asyncio
    async def test_video_media_class_sends_all_video_types_including_music_video(
        self, hass: HomeAssistant
    ) -> None:
        """The video media class maps to the same full set, including MusicVideo."""
        result, client = await _search(
            hass,
            SearchMediaQuery(search_query=TERM, media_filter_classes=[MediaClass.VIDEO]),
            hits=[{"Id": "mv-1", "Name": "Dark Video", "Type": "MusicVideo"}],
        )

        assert _sent_types(client) == "Episode,Movie,MusicVideo,Series,Video"
        assert _result_types(result) == {"musicvideo"}

    @pytest.mark.asyncio
    async def test_unmappable_content_type_falls_back_to_unfiltered(
        self, hass: HomeAssistant
    ) -> None:
        """A content type with no Emby mapping sends no filter and drops nothing."""
        result, client = await _search(
            hass,
            SearchMediaQuery(search_query=TERM, media_content_type=MediaType.APP),
        )

        assert _sent_types(client) is None
        assert len(result.result) == len(_mixed_hits())

    @pytest.mark.asyncio
    async def test_content_type_string_is_mapped(self, hass: HomeAssistant) -> None:
        """A plain string content type matches its MediaType value."""
        result, client = await _search(
            hass,
            SearchMediaQuery(search_query=TERM, media_content_type="music"),
        )

        assert _sent_types(client) == MUSIC_TYPES
        assert "movie" not in _result_types(result)


class TestMediaFilterClasses:
    """AC2: media_filter_classes maps to Emby types; unmappable filters do not drop."""

    @pytest.mark.asyncio
    async def test_music_media_class_filters_to_music_types(self, hass: HomeAssistant) -> None:
        """A music media-class filter limits the request and the results to music."""
        result, client = await _search(
            hass,
            SearchMediaQuery(search_query=TERM, media_filter_classes=[MediaClass.MUSIC]),
        )

        assert _sent_types(client) == MUSIC_TYPES
        assert "movie" not in _result_types(result)

    @pytest.mark.asyncio
    async def test_movie_media_class_filters_to_movie(self, hass: HomeAssistant) -> None:
        """A movie media-class filter sends and returns only Movie."""
        result, client = await _search(
            hass,
            SearchMediaQuery(search_query=TERM, media_filter_classes=[MediaClass.MOVIE]),
        )

        assert _sent_types(client) == "Movie"
        assert _result_types(result) == {"movie"}

    @pytest.mark.asyncio
    async def test_several_mappable_classes_union_their_types(self, hass: HomeAssistant) -> None:
        """Several mappable classes send the union of their Emby types."""
        _, client = await _search(
            hass,
            SearchMediaQuery(
                search_query=TERM,
                media_filter_classes=[MediaClass.MOVIE, MediaClass.TRACK],
            ),
        )

        assert _sent_types(client) == "Audio,Movie"

    @pytest.mark.asyncio
    async def test_empty_class_list_is_no_filter(self, hass: HomeAssistant) -> None:
        """An empty media_filter_classes list means no filter, as before."""
        result, client = await _search(
            hass,
            SearchMediaQuery(search_query=TERM, media_filter_classes=[]),
        )

        assert _sent_types(client) is None
        assert len(result.result) == len(_mixed_hits())

    @pytest.mark.asyncio
    async def test_unmappable_class_falls_back_to_unfiltered(self, hass: HomeAssistant) -> None:
        """A class with no Emby mapping sends no filter and drops nothing."""
        result, client = await _search(
            hass,
            SearchMediaQuery(search_query=TERM, media_filter_classes=[MediaClass.GAME]),
        )

        assert _sent_types(client) is None
        assert len(result.result) == len(_mixed_hits())

    @pytest.mark.asyncio
    async def test_mixed_mappable_and_unmappable_classes_fall_back_to_unfiltered(
        self, hass: HomeAssistant
    ) -> None:
        """One unmappable class among mappable ones must not hide its results."""
        result, client = await _search(
            hass,
            SearchMediaQuery(
                search_query=TERM,
                media_filter_classes=[MediaClass.MOVIE, MediaClass.GAME],
            ),
        )

        assert _sent_types(client) is None
        assert len(result.result) == len(_mixed_hits())


class TestCombinedFilters:
    """Content type and class filters together never widen the result set."""

    @pytest.mark.asyncio
    async def test_compatible_content_type_and_class_intersect(self, hass: HomeAssistant) -> None:
        """Video and movie class intersect to Movie, Series and Episode narrowed to Movie."""
        result, client = await _search(
            hass,
            SearchMediaQuery(
                search_query=TERM,
                media_content_type=MediaType.VIDEO,
                media_filter_classes=[MediaClass.MOVIE],
            ),
        )

        assert _sent_types(client) == "Movie"
        assert _result_types(result) == {"movie"}

    @pytest.mark.asyncio
    async def test_contradictory_content_type_and_class_return_empty_without_search(
        self, hass: HomeAssistant
    ) -> None:
        """Music content with a movie class matches nothing, so Emby is not asked."""
        result, client = await _search(
            hass,
            SearchMediaQuery(
                search_query=TERM,
                media_content_type=MediaType.MUSIC,
                media_filter_classes=[MediaClass.MOVIE],
            ),
        )

        assert result.result == []
        client.async_search_items.assert_not_called()

    @pytest.mark.asyncio
    async def test_class_filter_applies_when_content_type_unmappable(
        self, hass: HomeAssistant
    ) -> None:
        """An unmappable content type leaves a mappable class filter in force."""
        result, client = await _search(
            hass,
            SearchMediaQuery(
                search_query=TERM,
                media_content_type=MediaType.APP,
                media_filter_classes=[MediaClass.MUSIC],
            ),
        )

        assert _sent_types(client) == MUSIC_TYPES
        assert "movie" not in _result_types(result)


class TestResultsNeverExceedFilter:
    """AC3: even if Emby returns an excluded type, it is not passed to the caller."""

    @pytest.mark.asyncio
    async def test_excluded_types_from_server_are_dropped(self, hass: HomeAssistant) -> None:
        """An Emby response carrying a movie for a music query is filtered out."""
        result, _ = await _search(
            hass,
            SearchMediaQuery(search_query=TERM, media_content_type=MediaType.MUSIC),
        )

        assert all("movie" not in (hit.identifier or "") for hit in result.result)

    @pytest.mark.asyncio
    async def test_identifiers_and_user_scoping_unchanged_when_filtered(
        self, hass: HomeAssistant
    ) -> None:
        """Filtered hits keep the server prefix and the configured user (#353)."""
        result, client = await _search(
            hass,
            SearchMediaQuery(search_query=TERM, media_content_type=MediaType.MUSIC),
        )

        assert [hit.identifier for hit in result.result] == [
            f"{SERVER_A}/musicalbum/album-1",
            f"{SERVER_A}/musicartist/artist-1",
            f"{SERVER_A}/audio/track-1",
        ]
        assert client.async_search_items.call_args.kwargs["user_id"] == USER_A
