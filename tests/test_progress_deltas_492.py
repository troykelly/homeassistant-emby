"""Local progress deltas come only from complete push frames (Issue #492).

While push is healthy a PlaybackProgress frame is not reconciled over REST
(Issue #365), so a complete frame updates the published position and pause state
locally. A partial or mismatched frame changes nothing: neither the published
session nor the watch-time baseline.

The frames here are synthetic. They are not wire evidence from an Emby server.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.embymedia.const import DOMAIN
from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


TICKS = 10_000_000


def _snapshot(position: int = 10, paused: bool = False) -> dict[str, object]:
    """Build a Sessions entry that is playing item-1."""
    return {
        "Id": "sess-1",
        "DeviceId": "device-1",
        "DeviceName": "Living Room",
        "Client": "Emby Theater",
        "SupportsRemoteControl": True,
        "UserId": "user-1",
        "UserName": "alice",
        "NowPlayingItem": {"Id": "item-1", "Name": "Test Movie", "Type": "Movie"},
        "PlayState": {
            "PositionTicks": position * TICKS,
            "IsPaused": paused,
            "VolumeLevel": 50,
        },
    }


def _frame(position: int = 20, paused: bool = False) -> dict[str, object]:
    """Build a complete PlaybackProgress payload."""
    return {
        "UserId": "user-1",
        "PlaySessionId": "play-1",
        "DeviceId": "device-1",
        "ItemId": "item-1",
        "PlayState": {"PositionTicks": position * TICKS, "IsPaused": paused},
    }


def _coordinator(
    hass: HomeAssistant,
    client: MagicMock,
    entry: MagicMock,
    snapshot: dict[str, object] | None = None,
) -> EmbyDataUpdateCoordinator:
    """Return a coordinator with a healthy push that has published one snapshot."""
    client.async_get_sessions = AsyncMock(return_value=[])
    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id="server-492",
        server_name="Test Server",
        config_entry=entry,
    )
    coordinator._websocket_enabled = True
    coordinator._handle_websocket_message("Sessions", [snapshot or _snapshot()])
    return coordinator


def _state(coordinator: EmbyDataUpdateCoordinator) -> tuple[float, bool]:
    session = coordinator.get_session("device-1")
    assert session is not None
    assert session.play_state is not None
    return session.play_state.position_seconds, session.play_state.is_paused


async def test_complete_frame_updates_position_without_rest(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """A complete frame moves the published position and keeps other fields."""
    coordinator = _coordinator(hass, mock_emby_client, mock_config_entry)
    listener = MagicMock()
    unsub = coordinator.async_add_listener(listener)

    coordinator._handle_websocket_message("PlaybackProgress", _frame(position=20))
    await hass.async_block_till_done()
    unsub()

    assert _state(coordinator) == (20, False)
    session = coordinator.get_session("device-1")
    assert session is not None and session.play_state is not None
    assert session.play_state.volume_level == 0.5
    listener.assert_called_once()
    mock_emby_client.async_get_sessions.assert_not_awaited()


async def test_unchanged_complete_frame_does_not_notify(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """A frame equal to the published state causes no listener fan-out."""
    coordinator = _coordinator(hass, mock_emby_client, mock_config_entry)
    listener = MagicMock()
    unsub = coordinator.async_add_listener(listener)

    coordinator._handle_websocket_message("PlaybackProgress", _frame(position=10))
    unsub()

    listener.assert_not_called()


async def test_pause_delta_fires_each_event_once(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """Pause and resume applied locally still reach automations, exactly once."""
    er.async_get(hass).async_get_or_create(
        "media_player", DOMAIN, "server-492_device-1", suggested_object_id="living_room"
    )
    coordinator = _coordinator(hass, mock_emby_client, mock_config_entry)
    events = async_capture_events(hass, f"{DOMAIN}_event")

    coordinator._handle_websocket_message("PlaybackProgress", _frame(position=11, paused=True))
    coordinator._handle_websocket_message("Sessions", [_snapshot(position=11, paused=True)])
    coordinator._handle_websocket_message("PlaybackProgress", _frame(position=11, paused=False))
    await hass.async_block_till_done()

    assert [event.data["type"] for event in events] == ["playback_paused", "playback_resumed"]


PARTIAL_FRAMES: dict[str, dict[str, object]] = {
    "no_play_state": {"PlayState": None},
    "no_position": {"PlayState": {"IsPaused": True}},
    "no_pause_flag": {"PlayState": {"PositionTicks": 20 * TICKS}},
    "string_position": {"PlayState": {"PositionTicks": "200000000", "IsPaused": True}},
    "bool_position": {"PlayState": {"PositionTicks": True, "IsPaused": True}},
    "negative_position": {"PlayState": {"PositionTicks": -1, "IsPaused": True}},
    "string_pause_flag": {"PlayState": {"PositionTicks": 20 * TICKS, "IsPaused": "false"}},
    "no_item": {"ItemId": None},
    "other_item": {"ItemId": "item-2"},
    "no_user": {"UserId": None},
    "other_user": {"UserId": "user-2"},
    "no_device": {"DeviceId": None},
    "unknown_device": {"DeviceId": "device-9"},
}


@pytest.mark.parametrize("override", PARTIAL_FRAMES.values(), ids=PARTIAL_FRAMES.keys())
async def test_partial_or_mismatched_frame_is_not_applied(
    hass: HomeAssistant,
    mock_emby_client: MagicMock,
    mock_config_entry: MagicMock,
    override: dict[str, object],
) -> None:
    """Anything short of a complete, matching frame leaves published data alone."""
    coordinator = _coordinator(hass, mock_emby_client, mock_config_entry)
    before = coordinator.data

    coordinator._handle_websocket_message("PlaybackProgress", {**_frame(), **override})

    assert coordinator.data is before
    assert _state(coordinator) == (10, False)


async def test_item_id_may_come_from_now_playing_item(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """A frame that names the item only in NowPlayingItem is still complete."""
    coordinator = _coordinator(hass, mock_emby_client, mock_config_entry)
    frame = _frame()
    del frame["ItemId"]
    frame["NowPlayingItem"] = {"Id": "item-1"}

    coordinator._handle_websocket_message("PlaybackProgress", frame)

    assert _state(coordinator) == (20, False)


@pytest.mark.parametrize("missing", ["NowPlayingItem", "PlayState"])
async def test_frame_does_not_create_playback_the_snapshot_lacks(
    hass: HomeAssistant,
    mock_emby_client: MagicMock,
    mock_config_entry: MagicMock,
    missing: str,
) -> None:
    """A delta needs a published item and play state to apply to."""
    snapshot = _snapshot()
    del snapshot[missing]
    coordinator = _coordinator(hass, mock_emby_client, mock_config_entry, snapshot)
    before = coordinator.data

    coordinator._handle_websocket_message("PlaybackProgress", _frame())

    assert coordinator.data is before


async def test_frame_does_not_revive_a_failed_coordinator(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """After a failed update a delta must not publish over the outage."""
    coordinator = _coordinator(hass, mock_emby_client, mock_config_entry)
    coordinator.last_update_success = False
    before = coordinator.data

    coordinator._handle_websocket_message("PlaybackProgress", _frame())

    assert coordinator.data is before
    assert coordinator.last_update_success is False


async def test_stale_push_reconciles_instead_of_applying(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """Without a fresh snapshot, REST is authoritative and no delta is applied."""
    coordinator = _coordinator(hass, mock_emby_client, mock_config_entry)
    coordinator._last_sessions_push = None
    release = asyncio.Event()

    async def _slow_sessions() -> list[dict[str, object]]:
        await release.wait()
        return [_snapshot(position=99)]

    mock_emby_client.async_get_sessions = AsyncMock(side_effect=_slow_sessions)

    coordinator._handle_websocket_message("PlaybackProgress", _frame(position=20))
    assert _state(coordinator) == (10, False)
    release.set()
    await hass.async_block_till_done()

    assert _state(coordinator) == (99, False)
    await coordinator.async_shutdown_websocket()


@pytest.mark.parametrize("position", [None, "300000000", True, -1])
async def test_unusable_position_keeps_watch_time_baseline(
    hass: HomeAssistant,
    mock_emby_client: MagicMock,
    mock_config_entry: MagicMock,
    position: object,
) -> None:
    """A frame without a usable position must not reset the baseline to zero."""
    coordinator = _coordinator(hass, mock_emby_client, mock_config_entry)
    partial = _frame()
    partial["PlayState"] = {"PositionTicks": position, "IsPaused": False}

    coordinator._handle_websocket_message("PlaybackProgress", _frame(position=30))
    before = coordinator.get_user_watch_time("user-1")
    coordinator._handle_websocket_message("PlaybackProgress", partial)
    coordinator._handle_websocket_message("PlaybackProgress", _frame(position=40))

    assert coordinator.get_user_watch_time("user-1") - before == 10


async def test_first_frame_without_position_sets_no_baseline(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """A new play whose first frame has no position counts nothing for the next one."""
    coordinator = _coordinator(hass, mock_emby_client, mock_config_entry)
    coordinator._playback_sessions.clear()
    coordinator._device_index.clear()
    partial = _frame()
    partial["PlayState"] = {"IsPaused": False}

    coordinator._handle_websocket_message("PlaybackProgress", partial)
    coordinator._handle_websocket_message("PlaybackProgress", _frame(position=40))
    assert coordinator.get_user_watch_time("user-1") == 0
    coordinator._handle_websocket_message("PlaybackProgress", _frame(position=50))

    assert coordinator.get_user_watch_time("user-1") == 10
