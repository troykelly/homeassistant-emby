"""Local progress deltas require a complete, matching push frame (issue #492)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

TICKS = 10_000_000


@pytest.fixture
def coordinator(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> EmbyDataUpdateCoordinator:
    """Create a coordinator with a current playback snapshot and healthy push."""
    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=mock_emby_client,
        server_id="server-492",
        server_name="Test Server",
        config_entry=mock_config_entry,
    )
    mock_emby_client.async_get_sessions = AsyncMock()
    coordinator._websocket_enabled = True
    coordinator._handle_websocket_message(
        "Sessions",
        [
            {
                "Id": "session-1",
                "DeviceId": "device-1",
                "DeviceName": "TV",
                "Client": "Emby Theater",
                "SupportsRemoteControl": True,
                "NowPlayingItem": {"Id": "item-1", "Name": "Movie", "Type": "Movie"},
                "PlayState": {"PositionTicks": 10 * TICKS},
            }
        ],
    )
    return coordinator


def progress() -> dict[str, object]:
    """Return a synthetic complete progress frame, not a captured wire fixture."""
    return {
        "SessionId": "session-1",
        "DeviceId": "device-1",
        "ItemId": "item-1",
        "PositionTicks": 11 * TICKS,
    }


def test_complete_progress_updates_position_without_rest(
    coordinator: EmbyDataUpdateCoordinator,
) -> None:
    """Apply a complete matching frame to the published session only."""
    previous = coordinator.data["device-1"]
    coordinator._handle_websocket_message("PlaybackProgress", progress())
    assert coordinator.data["device-1"].play_state.position_seconds == 11
    assert previous.play_state.position_seconds == 10
    coordinator.client.async_get_sessions.assert_not_awaited()


@pytest.mark.parametrize("missing", ["SessionId", "DeviceId", "ItemId", "PositionTicks"])
def test_partial_progress_does_not_update_position(
    coordinator: EmbyDataUpdateCoordinator, missing: str
) -> None:
    """Reject each partial frame rather than infer missing identity or position."""
    frame = progress()
    del frame[missing]
    coordinator._handle_websocket_message("PlaybackProgress", frame)
    assert coordinator.data["device-1"].play_state.position_seconds == 10


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("SessionId", "other"),
        ("DeviceId", "other"),
        ("ItemId", "other"),
        ("PositionTicks", -1),
        ("PositionTicks", True),
        ("PositionTicks", "120000000"),
    ],
)
def test_mismatched_or_invalid_progress_does_not_update_position(
    coordinator: EmbyDataUpdateCoordinator, field: str, value: object
) -> None:
    """Reject an obsolete playback frame or invalid ticks."""
    frame = progress()
    frame[field] = value
    coordinator._handle_websocket_message("PlaybackProgress", frame)
    assert coordinator.data["device-1"].play_state.position_seconds == 10


def test_progress_does_not_update_without_healthy_snapshot(
    coordinator: EmbyDataUpdateCoordinator,
) -> None:
    """Leave snapshot state alone when push freshness is lost."""
    coordinator._websocket_enabled = False
    coordinator._handle_websocket_message("PlaybackProgress", progress())
    assert coordinator.data["device-1"].play_state.position_seconds == 10
