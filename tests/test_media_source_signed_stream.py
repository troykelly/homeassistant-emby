"""Resolver tests: media source returns HA-signed stream URLs, never a key (#342)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.media_source import MediaSourceItem

from custom_components.embymedia.const import DOMAIN
from custom_components.embymedia.media_source import EmbyMediaSource

SERVER_ID = "server-123"


def _resolver(coordinator: MagicMock) -> EmbyMediaSource:
    """Build a media source whose coordinator is the given mock."""
    media_source = EmbyMediaSource.__new__(EmbyMediaSource)
    media_source.hass = MagicMock()
    media_source.hass.data = {"core.uuid": "test-uuid"}
    media_source._active_sessions = {}
    media_source._get_coordinator = MagicMock(return_value=coordinator)
    return media_source


def _coordinator(*, audio: bool = False) -> MagicMock:
    """Return a coordinator whose stream helpers return signed proxy paths."""
    coordinator = MagicMock()
    coordinator.server_id = SERVER_ID
    coordinator.config_entry.options = {}
    coordinator.config_entry.data = {"user_id": "user-123"} if audio else {}
    coordinator.client.async_get_users = AsyncMock(
        return_value=[{"Id": "user-123", "Policy": {"IsDisabled": False}}]
    )
    coordinator.client.api_key = "super-secret-key"
    coordinator.client.base_url = "http://emby.local:8096"
    coordinator.get_stream_url = MagicMock(
        side_effect=lambda kind, item_id, params: (
            f"/api/embymedia/stream/{SERVER_ID}/{kind}/{item_id}?authSig=signed"
        )
    )
    # Issue #345: video negotiates through PlaybackInfo; a direct-capable source.
    coordinator.client.async_get_playback_info = AsyncMock(
        return_value={
            "MediaSources": [
                {
                    "Id": "src",
                    "Container": "mp4",
                    "SupportsDirectPlay": True,
                    "SupportsDirectStream": True,
                    "SupportsTranscoding": True,
                }
            ],
            "PlaySessionId": "signed-session",
        }
    )
    return coordinator


class TestResolverSignedStreams:
    """async_resolve_media hands clients signed proxy paths only."""

    @pytest.mark.asyncio
    async def test_video_resolves_to_signed_proxy_path(self) -> None:
        """A video resolves via get_stream_url('video'), not an Emby URL."""
        coordinator = _coordinator()
        media_source = _resolver(coordinator)
        item = MediaSourceItem(MagicMock(), DOMAIN, f"{SERVER_ID}/movie/movie-1", None)

        result = await media_source.async_resolve_media(item)

        coordinator.get_stream_url.assert_called_once()
        kind, item_id, _ = coordinator.get_stream_url.call_args.args
        assert kind == "video"
        assert item_id == "movie-1"
        assert result.url.startswith(f"/api/embymedia/stream/{SERVER_ID}/video/movie-1")
        assert "api_key" not in result.url
        assert "super-secret-key" not in result.url

    @pytest.mark.asyncio
    async def test_audio_resolves_to_signed_proxy_path(self) -> None:
        """An audio track resolves via get_stream_url('audio') with no key."""
        coordinator = _coordinator(audio=True)
        media_source = _resolver(coordinator)
        item = MediaSourceItem(MagicMock(), DOMAIN, f"{SERVER_ID}/track/track-1", None)

        result = await media_source.async_resolve_media(item)

        kind, item_id, params = coordinator.get_stream_url.call_args.args
        assert kind == "audio"
        assert item_id == "track-1"
        assert params["Container"] == "mp3,aac,m4a,flac,ogg"
        assert params["TranscodingContainer"] == "mp3"
        assert params["AudioCodec"] == "mp3"
        assert "PlaySessionId" in params
        assert "api_key" not in result.url
        assert "super-secret-key" not in result.url

    @pytest.mark.asyncio
    async def test_audio_mime_is_mpeg(self) -> None:
        """Audio resolution keeps the audio/mpeg MIME type."""
        media_source = _resolver(_coordinator(audio=True))
        item = MediaSourceItem(MagicMock(), DOMAIN, f"{SERVER_ID}/track/track-1", None)
        result = await media_source.async_resolve_media(item)
        assert result.mime_type == "audio/mpeg"
