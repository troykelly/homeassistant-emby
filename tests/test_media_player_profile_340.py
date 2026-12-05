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
        return_value=[{"Id": USER_A, "Name": "A"}, {"Id": USER_B, "Name": "B"}]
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
        coordinator.client.async_get_users = AsyncMock(return_value=[{"Id": USER_B, "Name": "B"}])
        coordinator.client.async_get_user_views = AsyncMock(return_value=[])

        player = EmbyMediaPlayer(coordinator, DEVICE_ID)
        with pytest.raises(BrowseError, match=USER_A):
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
    async def test_unscoped_resolve_returns_ids_unchanged(self) -> None:
        """Unscoped entry -> no API call; original ids returned, no session user used."""
        coordinator = _coordinator({}, {}, _session_b_first())
        coordinator.client.async_get_album_tracks = AsyncMock()

        player = EmbyMediaPlayer(coordinator, DEVICE_ID)
        ids = await player._resolve_play_media_ids("album", ["album-1"])

        coordinator.client.async_get_album_tracks.assert_not_called()
        assert ids == ["album-1"]

    @pytest.mark.asyncio
    async def test_unscoped_browse_raises_browse_error(self) -> None:
        """Unscoped entry -> BrowseError, and no session user is browsed."""
        from homeassistant.components.media_player import BrowseError

        coordinator = _coordinator({}, {}, _session_b_first())
        coordinator.client.async_get_user_views = AsyncMock()

        player = EmbyMediaPlayer(coordinator, DEVICE_ID)
        with pytest.raises(BrowseError, match="No Emby user is configured"):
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
