"""Entity-level profile tests for issue #340.

Entity-level search, browse, resolve and similar-items must use the config
entry's configured user, never the user of the entity's own session. Session
order and session identity must not leak into the profile.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.media_player.browse_media import (
    SearchMediaQuery,
)

from custom_components.embymedia.const import CONF_USER_ID
from custom_components.embymedia.media_player import EmbyMediaPlayer

USER_A = "user-a"
USER_B = "user-b"
DEVICE_ID = "device-123"


def _session(user_id: str | None) -> MagicMock:
    """Build a session mock belonging to the given user."""
    session = MagicMock()
    session.device_id = DEVICE_ID
    session.device_name = "Living Room"
    session.client_name = "Test Client"
    session.app_version = "1.0"
    session.is_playing = False
    session.supports_remote_control = True
    session.supported_commands = []
    session.play_state = None
    session.user_id = user_id
    session.now_playing = None
    return session


def _coordinator(
    entry_data: dict[str, str],
    entry_options: dict[str, str],
    session: MagicMock | None,
) -> MagicMock:
    """Build a server coordinator whose entry is scoped to entry_data/options."""
    coordinator = MagicMock()
    coordinator.config_entry = MagicMock()
    coordinator.config_entry.data = entry_data
    coordinator.config_entry.options = entry_options
    coordinator.get_session.return_value = session
    coordinator.get_image_url = MagicMock(return_value="http://emby/image")
    coordinator.client = MagicMock()
    coordinator.client.async_get_users = AsyncMock(
        return_value=[
            {"Id": USER_A, "Name": "A", "Policy": {"IsDisabled": False}},
            {"Id": USER_B, "Name": "B"},
        ]
    )
    return coordinator


def _session_b_first() -> MagicMock:
    """B is the active session for this device; A is the configured user."""
    return _session(USER_B)


class TestEntitySearchProfile340:
    """async_search_media uses the configured user."""

    @pytest.mark.asyncio
    async def test_search_requests_only_configured_user(self) -> None:
        """AC: A configured, B active -> search runs as A."""
        coordinator = _coordinator({CONF_USER_ID: USER_A}, {}, _session_b_first())
        coordinator.client.async_search_items = AsyncMock(return_value=[])

        player = EmbyMediaPlayer(coordinator, DEVICE_ID)
        await player.async_search_media(SearchMediaQuery(search_query="x"))

        coordinator.client.async_search_items.assert_awaited_once()
        assert coordinator.client.async_search_items.call_args.kwargs["user_id"] == USER_A

    @pytest.mark.asyncio
    async def test_search_with_no_active_session_uses_configured_user(self) -> None:
        """No client active -> search still runs as the configured user."""
        coordinator = _coordinator({CONF_USER_ID: USER_A}, {}, None)
        coordinator.client.async_search_items = AsyncMock(return_value=[])

        player = EmbyMediaPlayer(coordinator, DEVICE_ID)
        await player.async_search_media(SearchMediaQuery(search_query="x"))

        assert coordinator.client.async_search_items.call_args.kwargs["user_id"] == USER_A

    @pytest.mark.asyncio
    async def test_search_unscoped_entry_returns_empty_without_session_user(self) -> None:
        """Unscoped entry never borrows the session user for search."""
        coordinator = _coordinator({}, {}, _session_b_first())
        coordinator.client.async_search_items = AsyncMock(return_value=[])

        player = EmbyMediaPlayer(coordinator, DEVICE_ID)
        result = await player.async_search_media(SearchMediaQuery(search_query="x"))

        coordinator.client.async_search_items.assert_not_called()
        assert result.result == []


class TestEntityBrowseProfile340:
    """async_browse_media uses the configured user."""

    @pytest.mark.asyncio
    async def test_browse_root_requests_only_configured_user_views(self) -> None:
        """AC: A configured, B active -> browse requests only A's views."""
        coordinator = _coordinator({CONF_USER_ID: USER_A}, {}, _session_b_first())
        coordinator.client.async_get_user_views = AsyncMock(return_value=[])

        player = EmbyMediaPlayer(coordinator, DEVICE_ID)
        await player.async_browse_media()

        coordinator.client.async_get_user_views.assert_awaited_once_with(USER_A)

    @pytest.mark.asyncio
    async def test_browse_with_no_active_session_uses_configured_user(self) -> None:
        """No client active -> browse still shows A's views."""
        coordinator = _coordinator({CONF_USER_ID: USER_A}, {}, None)
        coordinator.client.async_get_user_views = AsyncMock(return_value=[])

        player = EmbyMediaPlayer(coordinator, DEVICE_ID)
        await player.async_browse_media()

        coordinator.client.async_get_user_views.assert_awaited_once_with(USER_A)

    @pytest.mark.asyncio
    async def test_browse_deleted_configured_user_does_not_fall_back(self) -> None:
        """A deleted -> error, and B's views are never requested."""
        from homeassistant.components.media_player import BrowseError

        coordinator = _coordinator({CONF_USER_ID: USER_A}, {}, _session_b_first())
        coordinator.client.async_get_users = AsyncMock(
            return_value=[{"Id": USER_B, "Name": "B", "Policy": {"IsDisabled": False}}]
        )
        coordinator.client.async_get_user_views = AsyncMock(return_value=[])

        player = EmbyMediaPlayer(coordinator, DEVICE_ID)
        with pytest.raises(BrowseError, match="profile is missing or disabled"):
            await player.async_browse_media()

        coordinator.client.async_get_user_views.assert_not_called()


class TestEntityResolveProfile340:
    """Entity-level resolve of playlist/album/season content uses A."""

    @pytest.mark.asyncio
    async def test_resolve_play_media_ids_uses_configured_user(self) -> None:
        """AC: resolve reads album tracks as A while B is active."""
        coordinator = _coordinator({CONF_USER_ID: USER_A}, {}, _session_b_first())
        coordinator.client.async_get_album_tracks = AsyncMock(return_value=[{"Id": "t1"}])

        player = EmbyMediaPlayer(coordinator, DEVICE_ID)
        ids = await player._resolve_play_media_ids("album", ["album-1"])

        coordinator.client.async_get_album_tracks.assert_awaited_once_with(USER_A, "album-1")
        assert ids == ["t1"]


class TestConfiguredUserSourceConsistency340:
    """The configured user is read from data, then options, everywhere."""

    @pytest.mark.asyncio
    async def test_options_stored_user_is_honoured_for_search(self) -> None:
        """A user stored only in options (not data) is the configured user."""
        coordinator = _coordinator({}, {CONF_USER_ID: USER_A}, _session_b_first())
        coordinator.client.async_search_items = AsyncMock(return_value=[])

        player = EmbyMediaPlayer(coordinator, DEVICE_ID)
        await player.async_search_media(SearchMediaQuery(search_query="x"))

        assert coordinator.client.async_search_items.call_args.kwargs["user_id"] == USER_A


class TestEntityUnscopedAndLookupFailure340:
    """Unscoped entries and user-lookup failures fail closed on the entity."""

    @pytest.mark.asyncio
    async def test_unscoped_resolve_rejects_playback(self) -> None:
        """Unscoped entry -> no album lookup and no fallback to a session user."""
        from homeassistant.components.media_player import BrowseError

        coordinator = _coordinator({}, {}, _session_b_first())
        coordinator.client.async_get_album_tracks = AsyncMock()

        player = EmbyMediaPlayer(coordinator, DEVICE_ID)
        with pytest.raises(BrowseError, match="No Emby browsing profile"):
            await player._resolve_play_media_ids("album", ["album-1"])

        coordinator.client.async_get_album_tracks.assert_not_called()

    @pytest.mark.asyncio
    async def test_unscoped_browse_raises_browse_error(self) -> None:
        """Unscoped entry -> BrowseError, and no session user is browsed."""
        from homeassistant.components.media_player import BrowseError

        coordinator = _coordinator({}, {}, _session_b_first())
        coordinator.client.async_get_user_views = AsyncMock()

        player = EmbyMediaPlayer(coordinator, DEVICE_ID)
        with pytest.raises(BrowseError, match="No Emby browsing profile is configured"):
            await player.async_browse_media()

        coordinator.client.async_get_user_views.assert_not_called()

    @pytest.mark.asyncio
    async def test_user_lookup_error_raises_browse_error_not_fallback(self) -> None:
        """A failed user lookup on the entity raises BrowseError, never browses B."""
        from homeassistant.components.media_player import BrowseError

        from custom_components.embymedia.exceptions import EmbyConnectionError

        coordinator = _coordinator({CONF_USER_ID: USER_A}, {}, _session_b_first())
        coordinator.client.async_get_users = AsyncMock(side_effect=EmbyConnectionError("down"))
        coordinator.client.async_get_user_views = AsyncMock()

        player = EmbyMediaPlayer(coordinator, DEVICE_ID)
        with pytest.raises(BrowseError, match="Could not verify"):
            await player.async_browse_media()

        coordinator.client.async_get_user_views.assert_not_called()


def _deleted_a_coordinator(item_mocks: dict[str, AsyncMock]) -> MagicMock:
    """A coordinator whose configured user A has been deleted; B is active."""
    coordinator = _coordinator({CONF_USER_ID: USER_A}, {}, _session_b_first())
    coordinator.client.async_get_users = AsyncMock(return_value=[{"Id": USER_B, "Name": "B"}])
    for name, mock in item_mocks.items():
        setattr(coordinator.client, name, mock)
    return coordinator


class TestDeletedConfiguredUserFailsClosed340:
    """F1: a deleted configured user raises before any upstream item call."""

    @pytest.mark.asyncio
    async def test_search_deleted_user_raises_and_makes_no_item_call(self) -> None:
        """Search with A deleted -> actionable error, zero search calls."""
        from homeassistant.components.media_player import BrowseError

        search = AsyncMock(return_value=[])
        coordinator = _deleted_a_coordinator({"async_search_items": search})
        player = EmbyMediaPlayer(coordinator, DEVICE_ID)

        with pytest.raises(BrowseError, match=USER_A):
            await player.async_search_media(SearchMediaQuery(search_query="x"))

        search.assert_not_called()

    @pytest.mark.asyncio
    async def test_resolve_deleted_user_raises_and_makes_no_item_call(self) -> None:
        """Resolve with A deleted -> actionable error, zero album-track calls."""
        from homeassistant.components.media_player import BrowseError

        tracks = AsyncMock(return_value=[{"Id": "t1"}])
        coordinator = _deleted_a_coordinator({"async_get_album_tracks": tracks})
        coordinator.client.async_get_users.return_value = [
            {"Id": USER_B, "Policy": {"IsDisabled": False}}
        ]
        player = EmbyMediaPlayer(coordinator, DEVICE_ID)

        with pytest.raises(BrowseError, match="profile is missing or disabled"):
            await player._resolve_play_media_ids("album", ["album-1"])

        tracks.assert_not_called()

    @pytest.mark.asyncio
    async def test_similar_items_deleted_user_warns_and_makes_no_item_call(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Similar items with A deleted -> warning naming A; zero similar calls."""
        import logging

        similar = AsyncMock(return_value=[])
        coordinator = _deleted_a_coordinator({"async_get_similar_items": similar})
        now_playing = MagicMock()
        now_playing.item_id = "item-1"
        session = _session(USER_B)
        session.now_playing = now_playing
        coordinator.get_session.return_value = session
        player = EmbyMediaPlayer(coordinator, DEVICE_ID)

        with caplog.at_level(logging.WARNING):
            await player.async_update_similar_items()

        similar.assert_not_called()
        assert any(
            USER_A in rec.getMessage() and rec.levelno == logging.WARNING for rec in caplog.records
        )


class TestSimilarItemsNonIdentityErrors340:
    """F1: only identity failures are promoted; other API errors stay quiet."""

    @pytest.mark.asyncio
    async def test_similar_items_api_error_is_swallowed_quietly(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A non-identity EmbyError keeps the debug swallow and clears the cache."""
        import logging

        from custom_components.embymedia.exceptions import EmbyConnectionError

        coordinator = _coordinator({CONF_USER_ID: USER_A}, {}, _session(USER_A))
        now_playing = MagicMock()
        now_playing.item_id = "item-1"
        coordinator.get_session.return_value.now_playing = now_playing
        coordinator.client.async_get_similar_items = AsyncMock(
            side_effect=EmbyConnectionError("down")
        )
        player = EmbyMediaPlayer(coordinator, DEVICE_ID)

        with caplog.at_level(logging.DEBUG):
            await player.async_update_similar_items()

        assert player._similar_items_cache is None
        assert not any(rec.levelno >= logging.WARNING for rec in caplog.records)
