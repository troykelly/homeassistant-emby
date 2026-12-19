"""Tests for issue #340: browse the configured Emby profile, not the first session.

Acceptance criteria:
1. With user A configured and user B active first, browse requests only A's views.
2. With no active clients, A still has the same library.
3. A missing/deleted configured user never silently switches to B.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.media_player.errors import BrowseError
from homeassistant.components.media_source import MediaSourceItem
from homeassistant.core import HomeAssistant

from custom_components.embymedia.const import CONF_USER_ID, DOMAIN
from tests.ha_test_support import MockConfigEntry

USER_A = "user-a"
USER_B = "user-b"
SERVER_ID = "test-server-id-12345"

# Issue #345: a direct-play-capable PlaybackInfo for the video negotiation.
DIRECT_PLAYBACK_INFO = {
    "MediaSources": [
        {
            "Id": "src",
            "Container": "mp4",
            "SupportsDirectPlay": True,
            "SupportsDirectStream": True,
            "SupportsTranscoding": True,
        }
    ],
    "PlaySessionId": "legacy-session",
}

VIEWS_A = [
    {"Id": "lib-a-movies", "Name": "A Movies", "CollectionType": "movies"},
]


def _make_entry(
    hass: HomeAssistant,
    data: dict[str, str],
    options: dict[str, str] | None = None,
) -> MockConfigEntry:
    """Create a config entry with the given data and options (user selection)."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Test Emby Server",
        options=options or {},
        data={
            "host": "emby.local",
            "port": 8096,
            "ssl": False,
            "api_key": "test-api-key-12345",
            "verify_ssl": True,
            **data,
        },
        unique_id=SERVER_ID,
        version=1,
    )
    entry.add_to_hass(hass)
    return entry


def _make_coordinator(
    entry: MockConfigEntry,
    sessions: dict[str, MagicMock],
    views_by_user: dict[str, list[dict[str, str]]],
    users: list[dict[str, str]],
) -> MagicMock:
    """Build a coordinator stub backed by a client that serves views per user."""
    client = MagicMock()

    async def _views(user_id: str) -> list[dict[str, str]]:
        return views_by_user.get(user_id, [])

    client.async_get_user_views = AsyncMock(side_effect=_views)
    client.async_get_users = AsyncMock(
        return_value=[{**user, "Policy": {"IsDisabled": False}} for user in users]
    )

    coordinator = MagicMock()
    coordinator.server_id = SERVER_ID
    coordinator.server_name = "Test Emby Server"
    coordinator.client = client
    coordinator.config_entry = entry
    coordinator.data = sessions
    coordinator.get_image_url = MagicMock(return_value="http://emby/image")
    entry.runtime_data = MagicMock(session_coordinator=coordinator)
    return coordinator


class TestProfileScopedBrowse340:
    """Browse must use the configured profile for the entry, not session order."""

    @pytest.mark.asyncio
    async def test_configured_user_views_only_when_other_user_active_first(
        self, hass: HomeAssistant
    ) -> None:
        """AC1: A configured, B active first -> only A's views are requested."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, {CONF_USER_ID: USER_A})
        # B's session is first in iteration order; A's is second.
        sessions = {
            "dev-b": MagicMock(user_id=USER_B),
            "dev-a": MagicMock(user_id=USER_A),
        }
        coordinator = _make_coordinator(
            entry,
            sessions,
            views_by_user={
                USER_A: VIEWS_A,
                USER_B: [{"Id": "b", "Name": "B", "CollectionType": "movies"}],
            },
            users=[{"Id": USER_A, "Name": "Alice"}, {"Id": USER_B, "Name": "Bob"}],
        )

        media_source = EmbyMediaSource(hass)
        result = await media_source.async_browse_media(
            MediaSourceItem(hass, DOMAIN, SERVER_ID, None)
        )

        requested = [c.args[0] for c in coordinator.client.async_get_user_views.call_args_list]
        assert requested == [USER_A]
        assert [child.title for child in result.children] == [
            "A Movies",
            "Continue Watching",
            "Favorites",
        ]

    @pytest.mark.asyncio
    async def test_no_active_clients_still_returns_configured_library(
        self, hass: HomeAssistant
    ) -> None:
        """AC2: no clients connected -> A still gets the same library."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, {CONF_USER_ID: USER_A})
        coordinator = _make_coordinator(
            entry,
            sessions={},
            views_by_user={USER_A: VIEWS_A},
            users=[{"Id": USER_A, "Name": "Alice"}],
        )

        media_source = EmbyMediaSource(hass)
        result = await media_source.async_browse_media(
            MediaSourceItem(hass, DOMAIN, SERVER_ID, None)
        )

        coordinator.client.async_get_user_views.assert_awaited_once_with(USER_A)
        assert [child.title for child in result.children] == [
            "A Movies",
            "Continue Watching",
            "Favorites",
        ]

    @pytest.mark.asyncio
    async def test_deleted_configured_user_does_not_fall_back_to_active_user(
        self, hass: HomeAssistant
    ) -> None:
        """AC3: A deleted, B active -> no B library; actionable error."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, {CONF_USER_ID: USER_A})
        coordinator = _make_coordinator(
            entry,
            sessions={"dev-b": MagicMock(user_id=USER_B)},
            views_by_user={USER_B: [{"Id": "b", "Name": "B", "CollectionType": "movies"}]},
            # A has been deleted from Emby; only B remains.
            users=[{"Id": USER_B, "Name": "Bob"}],
        )

        media_source = EmbyMediaSource(hass)
        with pytest.raises(BrowseError, match="profile is missing or disabled") as excinfo:
            await media_source.async_browse_media(MediaSourceItem(hass, DOMAIN, SERVER_ID, None))

        coordinator.client.async_get_user_views.assert_not_called()
        assert USER_A not in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_unscoped_entry_does_not_use_session_user(self, hass: HomeAssistant) -> None:
        """Unscoped entry (admin context) never borrows a session's identity."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, {})
        coordinator = _make_coordinator(
            entry,
            sessions={"dev-b": MagicMock(user_id=USER_B)},
            views_by_user={USER_B: [{"Id": "b", "Name": "B", "CollectionType": "movies"}]},
            users=[{"Id": USER_B, "Name": "Bob"}],
        )

        media_source = EmbyMediaSource(hass)
        with pytest.raises(BrowseError, match="No Emby browsing profile"):
            await media_source.async_browse_media(MediaSourceItem(hass, DOMAIN, SERVER_ID, None))

        coordinator.client.async_get_user_views.assert_not_called()


class TestConfiguredUserVerification340:
    """Verifying the configured user fails closed, never falling back."""

    @pytest.mark.asyncio
    async def test_user_lookup_error_raises_browse_error_without_fallback(
        self, hass: HomeAssistant
    ) -> None:
        """An error verifying A raises BrowseError and never browses B."""
        from custom_components.embymedia.exceptions import EmbyConnectionError
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, {CONF_USER_ID: USER_A})
        coordinator = _make_coordinator(
            entry,
            sessions={"dev-b": MagicMock(user_id=USER_B)},
            views_by_user={USER_B: [{"Id": "b", "Name": "B", "CollectionType": "movies"}]},
            users=[],
        )
        coordinator.client.async_get_users = AsyncMock(side_effect=EmbyConnectionError("down"))

        media_source = EmbyMediaSource(hass)
        with pytest.raises(BrowseError, match="Could not verify"):
            await media_source.async_browse_media(MediaSourceItem(hass, DOMAIN, SERVER_ID, None))

        coordinator.client.async_get_user_views.assert_not_called()


class TestConfiguredUserSourceConsistency340Media:
    """media_source reads the configured user from data, then options."""

    @pytest.mark.asyncio
    async def test_options_stored_user_is_honoured_for_browse(self, hass: HomeAssistant) -> None:
        """A user stored only in options is the configured user for browse."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, {}, options={CONF_USER_ID: USER_A})
        coordinator = _make_coordinator(
            entry,
            sessions={"dev-b": MagicMock(user_id=USER_B)},
            views_by_user={USER_A: VIEWS_A},
            users=[{"Id": USER_A, "Name": "Alice"}],
        )

        media_source = EmbyMediaSource(hass)
        result = await media_source.async_browse_media(
            MediaSourceItem(hass, DOMAIN, SERVER_ID, None)
        )

        coordinator.client.async_get_user_views.assert_awaited_once_with(USER_A)
        assert [child.title for child in result.children] == [
            "A Movies",
            "Continue Watching",
            "Favorites",
        ]


class TestAudioUnscopedRequest340:
    """Unscoped audio resolution must not send a user identity."""

    @pytest.mark.asyncio
    async def test_unscoped_audio_request_has_no_user_id(self, hass: HomeAssistant) -> None:
        """Unscoped entry -> the universal audio URL carries no UserId."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, {})
        coordinator = _make_coordinator(
            entry,
            sessions={"dev-b": MagicMock(user_id=USER_B)},
            views_by_user={},
            users=[],
        )
        coordinator.get_stream_url = MagicMock(return_value="/stream")

        media_source = EmbyMediaSource(hass)
        media_source.register_session = MagicMock()  # type: ignore[method-assign]
        item = MediaSourceItem(hass, DOMAIN, f"{SERVER_ID}/track/track-1", None)
        await media_source.async_resolve_media(item)

        params = coordinator.get_stream_url.call_args.args[2]
        assert "UserId" not in params

    @pytest.mark.asyncio
    async def test_configured_user_resolve_uses_a_while_b_active(self, hass: HomeAssistant) -> None:
        """AC: configured A resolves audio as A while B is the active session."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, {CONF_USER_ID: USER_A})
        coordinator = _make_coordinator(
            entry,
            sessions={"dev-b": MagicMock(user_id=USER_B)},
            views_by_user={},
            users=[{"Id": USER_A, "Name": "A"}],
        )
        coordinator.get_stream_url = MagicMock(return_value="/stream")

        media_source = EmbyMediaSource(hass)
        media_source.register_session = MagicMock()  # type: ignore[method-assign]
        item = MediaSourceItem(hass, DOMAIN, f"{SERVER_ID}/track/track-1", None)
        await media_source.async_resolve_media(item)

        params = coordinator.get_stream_url.call_args.args[2]
        assert params["UserId"] == USER_A


class TestVideoResolveScoped401:
    """Issue #401: video stream resolution carries the configured user, never a session user."""

    @pytest.mark.asyncio
    async def test_configured_user_video_resolve_uses_a_while_b_active(
        self, hass: HomeAssistant
    ) -> None:
        """AC: configured A resolves video as A while B's session is active first."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, {CONF_USER_ID: USER_A})
        coordinator = _make_coordinator(
            entry,
            sessions={"dev-b": MagicMock(user_id=USER_B)},
            views_by_user={},
            users=[{"Id": USER_A, "Name": "A"}],
        )
        coordinator.get_stream_url = MagicMock(return_value="/stream")
        coordinator.client.async_get_playback_info = AsyncMock(return_value=DIRECT_PLAYBACK_INFO)

        media_source = EmbyMediaSource(hass)
        item = MediaSourceItem(hass, DOMAIN, f"{SERVER_ID}/movie/movie-1", None)
        await media_source.async_resolve_media(item)

        kind, item_id, params = coordinator.get_stream_url.call_args.args
        assert kind == "video"
        assert item_id == "movie-1"
        assert params["UserId"] == USER_A
        assert USER_B not in params.values()

    @pytest.mark.asyncio
    async def test_unscoped_video_resolve_sends_no_user_id(self, hass: HomeAssistant) -> None:
        """Unscoped entry -> video resolves with no UserId and no session fallback."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, {})
        coordinator = _make_coordinator(
            entry,
            sessions={"dev-b": MagicMock(user_id=USER_B)},
            views_by_user={},
            users=[],
        )
        coordinator.get_stream_url = MagicMock(return_value="/stream")
        coordinator.client.async_get_playback_info = AsyncMock(return_value=DIRECT_PLAYBACK_INFO)

        media_source = EmbyMediaSource(hass)
        item = MediaSourceItem(hass, DOMAIN, f"{SERVER_ID}/movie/movie-1", None)
        await media_source.async_resolve_media(item)

        params = coordinator.get_stream_url.call_args.args[2]
        assert "UserId" not in params
        assert USER_B not in params.values()


class TestArtworkScoped401:
    """Issue #401: artwork is derived from the configured user's items, never a session user."""

    @pytest.mark.asyncio
    async def test_library_artwork_comes_from_configured_user_views(
        self, hass: HomeAssistant
    ) -> None:
        """AC: with B active first, the library thumbnail is A's view artwork only."""
        from custom_components.embymedia.media_source import EmbyMediaSource

        entry = _make_entry(hass, {CONF_USER_ID: USER_A})
        views_a = [
            {
                "Id": "lib-a-movies",
                "Name": "A Movies",
                "CollectionType": "movies",
                "ImageTags": {"Primary": "tag-a"},
            }
        ]
        coordinator = _make_coordinator(
            entry,
            sessions={"dev-b": MagicMock(user_id=USER_B)},
            views_by_user={USER_A: views_a, USER_B: [{"Id": "lib-b", "Name": "B"}]},
            users=[{"Id": USER_A, "Name": "A"}],
        )

        media_source = EmbyMediaSource(hass)
        result = await media_source.async_browse_media(
            MediaSourceItem(hass, DOMAIN, SERVER_ID, None)
        )

        coordinator.client.async_get_user_views.assert_awaited_once_with(USER_A)
        assert [child.title for child in result.children] == [
            "A Movies",
            "Continue Watching",
            "Favorites",
        ]
        coordinator.get_image_url.assert_called_once_with("lib-a-movies")
        assert result.children[0].thumbnail == "http://emby/image"
