"""Tests for MediaSource transcoding session management (Phase 13.7).

Issue #347: sessions are keyed by owning config entry id; cleanup is per entry.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.embymedia.media_source import EmbyMediaSource

ENTRY_A = "entry-a"
ENTRY_B = "entry-b"


class TestSessionTracking:
    """Tests for transcoding session tracking."""

    def test_init_creates_empty_registry(self) -> None:
        """Test that __init__ creates an empty per-entry registry."""
        media_source = EmbyMediaSource.__new__(EmbyMediaSource)
        media_source.__init__(MagicMock())  # type: ignore[misc]

        assert hasattr(media_source, "_active_sessions")
        assert media_source._active_sessions == {}

    def test_register_session_adds_to_entry(self) -> None:
        """Test registering a transcoding session under its owning entry."""
        media_source = EmbyMediaSource.__new__(EmbyMediaSource)
        media_source.hass = MagicMock()
        media_source._active_sessions = {}

        media_source.register_session(ENTRY_A, "play-session-123", "device-abc")

        assert media_source.get_active_sessions(ENTRY_A) == {"play-session-123": "device-abc"}
        assert media_source.get_active_sessions(ENTRY_B) == {}

    def test_get_active_sessions_returns_copy(self) -> None:
        """Test getting an entry's sessions returns a copy, not the live map."""
        media_source = EmbyMediaSource.__new__(EmbyMediaSource)
        media_source.hass = MagicMock()
        media_source._active_sessions = {}
        media_source.register_session(ENTRY_A, "session-1", "device-1")
        media_source.register_session(ENTRY_A, "session-2", "device-2")

        sessions = media_source.get_active_sessions(ENTRY_A)

        assert sessions == {"session-1": "device-1", "session-2": "device-2"}
        sessions["session-3"] = "device-3"
        assert "session-3" not in media_source.get_active_sessions(ENTRY_A)


class TestSessionCleanup:
    """Tests for per-entry session cleanup on unload."""

    @pytest.mark.asyncio
    async def test_cleanup_stops_only_that_entrys_sessions(self) -> None:
        """Cleanup stops each session of the given entry and releases them."""
        media_source = EmbyMediaSource.__new__(EmbyMediaSource)
        media_source.hass = MagicMock()
        media_source._active_sessions = {}
        media_source.register_session(ENTRY_A, "session-1", "device-1")
        media_source.register_session(ENTRY_A, "session-2", "device-2")
        media_source.register_session(ENTRY_B, "session-3", "device-3")

        mock_coordinator = MagicMock()
        mock_coordinator.client.async_stop_transcoding = AsyncMock()

        await media_source.async_cleanup_entry_sessions(ENTRY_A, mock_coordinator)

        assert mock_coordinator.client.async_stop_transcoding.call_count == 2
        assert media_source.get_active_sessions(ENTRY_A) == {}
        assert media_source.get_active_sessions(ENTRY_B) == {"session-3": "device-3"}

    @pytest.mark.asyncio
    async def test_cleanup_handles_errors_gracefully(self) -> None:
        """Cleanup continues even if one stop fails, and still releases records."""
        media_source = EmbyMediaSource.__new__(EmbyMediaSource)
        media_source.hass = MagicMock()
        media_source._active_sessions = {}
        media_source.register_session(ENTRY_A, "session-1", "device-1")
        media_source.register_session(ENTRY_A, "session-2", "device-2")

        mock_coordinator = MagicMock()
        mock_coordinator.client.async_stop_transcoding = AsyncMock(
            side_effect=[Exception("Network error"), None]
        )

        await media_source.async_cleanup_entry_sessions(ENTRY_A, mock_coordinator)

        assert mock_coordinator.client.async_stop_transcoding.call_count == 2
        assert media_source.get_active_sessions(ENTRY_A) == {}

    @pytest.mark.asyncio
    async def test_cleanup_empty_entry_does_nothing(self) -> None:
        """Cleanup for an entry with no sessions makes no stop calls."""
        media_source = EmbyMediaSource.__new__(EmbyMediaSource)
        media_source.hass = MagicMock()
        media_source._active_sessions = {}

        mock_coordinator = MagicMock()
        mock_coordinator.client.async_stop_transcoding = AsyncMock()

        await media_source.async_cleanup_entry_sessions(ENTRY_A, mock_coordinator)

        mock_coordinator.client.async_stop_transcoding.assert_not_called()
