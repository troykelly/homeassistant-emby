"""Safe local playback-progress reconciliation for complete push frames (#492)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.test_progress_reconciliation_365 import (
    _make_coordinator,
    _mark_websocket_healthy,
    _progress,
    _session_frame,
)

if TYPE_CHECKING:
    from unittest.mock import MagicMock

    from homeassistant.core import HomeAssistant


@pytest.mark.asyncio
async def test_complete_progress_frame_updates_local_session_without_rest(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """A complete matching frame updates exposed position while push is healthy."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    coordinator._last_sessions_push = coordinator._monotonic()
    coordinator._websocket_enabled = True
    coordinator._handle_websocket_message(
        "Sessions",
        [
            _session_frame(
                NowPlayingItem={"Id": "item-1", "Name": "Test Movie", "Type": "Movie"},
                PlayState={"PositionTicks": 0, "IsPaused": False},
            )
        ],
    )
    await hass.async_block_till_done()
    before = mock_emby_client.async_get_sessions.await_count

    coordinator._handle_websocket_message("PlaybackProgress", _progress(42))

    assert coordinator.get_session("device-1").play_state.position_seconds == 42
    assert mock_emby_client.async_get_sessions.await_count == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "partial",
    [
        {"DeviceId": "device-1", "PositionTicks": 42 * 10_000_000},
        {"UserId": "user-1", "DeviceId": "device-1", "PositionTicks": 42 * 10_000_000},
        {"UserId": "user-1", "PlaySessionId": "play-1", "PositionTicks": 42 * 10_000_000},
    ],
)
async def test_partial_progress_frame_does_not_change_local_session(
    hass: HomeAssistant,
    mock_emby_client: MagicMock,
    mock_config_entry: MagicMock,
    partial: dict[str, Any],
) -> None:
    """Missing session identity/item metadata prevents unsafe local mutation."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    coordinator._handle_websocket_message(
        "Sessions",
        [
            _session_frame(
                NowPlayingItem={"Id": "item-1", "Name": "Test Movie", "Type": "Movie"},
                PlayState={"PositionTicks": 0, "IsPaused": False},
            )
        ],
    )
    await hass.async_block_till_done()
    before = coordinator.get_session("device-1")

    coordinator._last_sessions_push = coordinator._monotonic()
    coordinator._websocket_enabled = True
    coordinator._handle_websocket_message("PlaybackProgress", partial)

    assert coordinator.get_session("device-1") == before
