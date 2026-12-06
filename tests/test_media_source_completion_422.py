"""Issue #422: audio sessions retire when playback completes, not only by TTL.

Acceptance:
1. A PlaybackStopped frame for a tracked audio play session releases that
   record from the owning entry's registry at once.
2. Release touches only the named record: other records of the same entry and
   other entries are kept, and no transcode stop request is sent.
3. A PlaybackStopped frame with no matching record changes nothing.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.media_source.const import MEDIA_SOURCE_DATA
from homeassistant.core import HomeAssistant

from custom_components.embymedia.const import DOMAIN
from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator
from custom_components.embymedia.media_source import EmbyMediaSource

SERVER_ID = "server-1"
ENTRY_A = "entry-a"
ENTRY_B = "entry-b"
DEVICE_ID = "device-x"


def _mock_hass() -> MagicMock:
    """Return a hass double whose data holds a real media source."""
    hass = MagicMock(spec=HomeAssistant)
    hass.async_create_task = MagicMock(side_effect=_close_coroutine)
    return hass


def _close_coroutine(coro: object, *args: object, **kwargs: object) -> MagicMock:
    """Close a coroutine handed to async_create_task so no warning is raised."""
    close = getattr(coro, "close", None)
    if close is not None:
        close()
    return MagicMock()


def _coordinator(hass: MagicMock, entry_id: str) -> EmbyDataUpdateCoordinator:
    """Return a coordinator bound to one config entry id."""
    client = MagicMock()
    client.async_get_sessions = AsyncMock(return_value=[])
    entry = MagicMock()
    entry.entry_id = entry_id
    entry.data = {}
    entry.options = {}
    return EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id=SERVER_ID,
        server_name="Test Server",
        config_entry=entry,
    )


class TestReleaseSession:
    """The media source releases one record on playback completion."""

    def test_release_removes_only_the_named_record(self, hass: HomeAssistant) -> None:
        """AC 1 and 2: the named record is removed; its siblings stay."""
        source = EmbyMediaSource(hass)
        source.register_session(ENTRY_A, "a-1", DEVICE_ID)
        source.register_session(ENTRY_A, "a-2", DEVICE_ID)
        source.register_session(ENTRY_B, "b-1", DEVICE_ID)

        source.release_session(ENTRY_A, "a-1")

        assert source.get_active_sessions(ENTRY_A) == {"a-2": DEVICE_ID}
        assert source.get_active_sessions(ENTRY_B) == {"b-1": DEVICE_ID}

    def test_release_last_record_drops_the_entry(self, hass: HomeAssistant) -> None:
        """AC 1: releasing the only record leaves the entry with no sessions."""
        source = EmbyMediaSource(hass)
        source.register_session(ENTRY_A, "a-1", DEVICE_ID)

        source.release_session(ENTRY_A, "a-1")

        assert source.get_active_sessions(ENTRY_A) == {}

    def test_release_unknown_session_is_a_no_op(self, hass: HomeAssistant) -> None:
        """AC 3: an unknown play session id leaves the registry unchanged."""
        source = EmbyMediaSource(hass)
        source.register_session(ENTRY_A, "a-1", DEVICE_ID)

        source.release_session(ENTRY_A, "missing")
        source.release_session("entry-unknown", "a-1")

        assert source.get_active_sessions(ENTRY_A) == {"a-1": DEVICE_ID}

    def test_release_sends_no_stop_request(self, hass: HomeAssistant) -> None:
        """AC 2: playback already ended, so release never calls the transcode stop."""
        source = EmbyMediaSource(hass)
        coordinator = _coordinator(_mock_hass(), ENTRY_A)
        coordinator.client.async_stop_transcoding = AsyncMock()
        source.register_session(ENTRY_A, "a-1", DEVICE_ID)

        source.release_session(ENTRY_A, "a-1")

        coordinator.client.async_stop_transcoding.assert_not_called()


class TestPlaybackStoppedRetiresAudio:
    """A PlaybackStopped frame retires the matching audio session at once."""

    @pytest.mark.asyncio
    async def test_playback_stopped_releases_matching_audio_session(self) -> None:
        """AC 1: the PlaySessionId of a stopped playback releases its record."""
        hass = _mock_hass()
        source = EmbyMediaSource(hass)
        hass.data = {MEDIA_SOURCE_DATA: {DOMAIN: source}}
        source.register_session(ENTRY_A, "play-42", DEVICE_ID)
        coordinator = _coordinator(hass, ENTRY_A)

        coordinator._handle_websocket_message(
            "PlaybackStopped",
            {"UserId": "user-1", "DeviceId": DEVICE_ID, "PlaySessionId": "play-42"},
        )

        assert source.get_active_sessions(ENTRY_A) == {}

    def test_playback_stopped_keeps_other_playbacks(self) -> None:
        """AC 2: a stop for one play session keeps a concurrent one."""
        hass = _mock_hass()
        source = EmbyMediaSource(hass)
        hass.data = {MEDIA_SOURCE_DATA: {DOMAIN: source}}
        source.register_session(ENTRY_A, "play-42", DEVICE_ID)
        source.register_session(ENTRY_A, "play-43", DEVICE_ID)
        coordinator = _coordinator(hass, ENTRY_A)

        coordinator._handle_websocket_message(
            "PlaybackStopped",
            {"UserId": "user-1", "DeviceId": DEVICE_ID, "PlaySessionId": "play-42"},
        )

        assert source.get_active_sessions(ENTRY_A) == {"play-43": DEVICE_ID}

    def test_playback_stopped_without_media_source_does_not_raise(self) -> None:
        """AC 3: no media source yet (no audio resolved) means nothing to release."""
        hass = _mock_hass()
        hass.data = {}
        coordinator = _coordinator(hass, ENTRY_A)

        coordinator._handle_websocket_message(
            "PlaybackStopped",
            {"UserId": "user-1", "DeviceId": DEVICE_ID, "PlaySessionId": "play-42"},
        )
