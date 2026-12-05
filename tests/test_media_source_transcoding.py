"""Tests for MediaSource transcoding resolution (Phase 13.5)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from custom_components.embymedia.const import (
    MediaSourceInfo,
)
from custom_components.embymedia.media_source import (
    EmbyMediaSource,
)

if TYPE_CHECKING:
    pass


class TestMediaSourceSelection:
    """Tests for _select_media_source method."""

    def test_select_media_source_prefers_direct_stream(self) -> None:
        """Test that direct stream source is preferred."""
        media_source = EmbyMediaSource.__new__(EmbyMediaSource)

        sources: list[MediaSourceInfo] = [
            {
                "Id": "source-1",
                "Container": "mkv",
                "SupportsDirectPlay": False,
                "SupportsDirectStream": False,
                "SupportsTranscoding": True,
            },
            {
                "Id": "source-2",
                "Container": "mp4",
                "SupportsDirectPlay": False,
                "SupportsDirectStream": True,
                "SupportsTranscoding": True,
            },
        ]

        selected = media_source._select_media_source(sources)
        assert selected["Id"] == "source-2"
        assert selected["SupportsDirectStream"] is True

    def test_select_media_source_falls_back_to_transcoding(self) -> None:
        """Test fallback to transcoding when direct stream not available."""
        media_source = EmbyMediaSource.__new__(EmbyMediaSource)

        sources: list[MediaSourceInfo] = [
            {
                "Id": "source-1",
                "Container": "mkv",
                "SupportsDirectPlay": False,
                "SupportsDirectStream": False,
                "SupportsTranscoding": True,
            },
        ]

        selected = media_source._select_media_source(sources)
        assert selected["Id"] == "source-1"
        assert selected["SupportsTranscoding"] is True

    def test_select_media_source_empty_list_raises(self) -> None:
        """Test that empty source list raises error."""
        media_source = EmbyMediaSource.__new__(EmbyMediaSource)

        sources: list[MediaSourceInfo] = []

        with pytest.raises(ValueError, match="No media sources available"):
            media_source._select_media_source(sources)

    def test_select_media_source_prefers_direct_play(self) -> None:
        """Test that direct play is most preferred."""
        media_source = EmbyMediaSource.__new__(EmbyMediaSource)

        sources: list[MediaSourceInfo] = [
            {
                "Id": "source-1",
                "Container": "mp4",
                "SupportsDirectPlay": True,
                "SupportsDirectStream": True,
                "SupportsTranscoding": True,
            },
            {
                "Id": "source-2",
                "Container": "mp4",
                "SupportsDirectPlay": False,
                "SupportsDirectStream": True,
                "SupportsTranscoding": True,
            },
        ]

        selected = media_source._select_media_source(sources)
        assert selected["Id"] == "source-1"
        assert selected["SupportsDirectPlay"] is True

    def test_select_media_source_fallback_no_capabilities(self) -> None:
        """Test fallback when no capability flags are set."""
        media_source = EmbyMediaSource.__new__(EmbyMediaSource)

        # Source with no capability flags - rare edge case
        sources: list[MediaSourceInfo] = [
            {
                "Id": "source-1",
                "Container": "mp4",
                "SupportsDirectPlay": False,
                "SupportsDirectStream": False,
                "SupportsTranscoding": False,
            },
        ]

        # Should still return the first source as fallback
        selected = media_source._select_media_source(sources)
        assert selected["Id"] == "source-1"


class TestGetDeviceProfile:
    """Tests for _get_device_profile method."""

    def test_get_device_profile_default(self) -> None:
        """Test getting default device profile."""
        from custom_components.embymedia.profiles import UNIVERSAL_PROFILE

        media_source = EmbyMediaSource.__new__(EmbyMediaSource)

        mock_coordinator = MagicMock()
        # No transcoding_profile in options
        mock_coordinator.config_entry.options = {}

        profile = media_source._get_device_profile(mock_coordinator)

        assert profile["Name"] == UNIVERSAL_PROFILE["Name"]

    def test_get_device_profile_chromecast(self) -> None:
        """Test getting chromecast device profile from config."""
        from custom_components.embymedia.profiles import CHROMECAST_PROFILE

        media_source = EmbyMediaSource.__new__(EmbyMediaSource)

        mock_coordinator = MagicMock()
        mock_coordinator.config_entry.options = {"transcoding_profile": "chromecast"}

        profile = media_source._get_device_profile(mock_coordinator)

        assert profile["Name"] == CHROMECAST_PROFILE["Name"]

    def test_get_device_profile_unknown_falls_back_to_universal(self) -> None:
        """Test unknown profile falls back to universal."""
        from custom_components.embymedia.profiles import UNIVERSAL_PROFILE

        media_source = EmbyMediaSource.__new__(EmbyMediaSource)

        mock_coordinator = MagicMock()
        mock_coordinator.config_entry.options = {"transcoding_profile": "unknown"}

        profile = media_source._get_device_profile(mock_coordinator)

        assert profile["Name"] == UNIVERSAL_PROFILE["Name"]
