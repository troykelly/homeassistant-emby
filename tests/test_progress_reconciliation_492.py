"""Safe local playback-progress reconciliation for complete push frames (#492)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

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

    from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator


def _active_snapshot(coordinator: EmbyDataUpdateCoordinator) -> None:
    """Install a current local active session with a fresh push snapshot."""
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


def _play_record(coordinator: EmbyDataUpdateCoordinator) -> None:
    """Seed a playback record associated with the active session."""
    coordinator._playback_sessions["user-1:play-1"] = {
        "device_id": "device-1",
        "item_id": "item-1",
        "user_id": "user-1",
    }
    coordinator._device_index["device-1"] = {"user-1:play-1"}


@pytest.mark.asyncio
async def test_reconciliation_ignores_progress_revision_for_removed_device(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """A revision for a removed device cannot preserve stale session data."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    _active_snapshot(coordinator)
    await hass.async_block_till_done()
    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed_sessions() -> list[dict[str, Any]]:
        started.set()
        await release.wait()
        return [
            _session_frame(
                NowPlayingItem={"Id": "item-1", "Name": "Test Movie", "Type": "Movie"},
                PlayState={"PositionTicks": 5 * 10_000_000, "IsPaused": False},
            )
        ]

    mock_emby_client.async_get_sessions.side_effect = delayed_sessions
    refresh = hass.async_create_task(coordinator._async_update_data())
    await started.wait()
    coordinator.data = {}
    coordinator._progress_revision["device-1"] = 1
    release.set()
    result = await refresh
    assert set(result) == {"device-1"}


@pytest.mark.asyncio
async def test_complete_progress_frame_updates_local_session_without_rest(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """A complete matching frame updates exposed position while push is healthy."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    _active_snapshot(coordinator)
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
    _active_snapshot(coordinator)
    await hass.async_block_till_done()
    before = coordinator.get_session("device-1")

    coordinator._handle_websocket_message("PlaybackProgress", partial)

    assert coordinator.get_session("device-1") == before


@pytest.mark.asyncio
async def test_progress_does_not_recover_unavailable_state(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """A push delta cannot mark a failed coordinator refresh successful."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    _active_snapshot(coordinator)
    await hass.async_block_till_done()
    coordinator.last_update_success = False
    original_data = coordinator.data
    with patch.object(coordinator, "async_set_updated_data") as update:
        coordinator._handle_websocket_message("PlaybackProgress", _progress(42))
    assert coordinator.data == original_data
    update.assert_not_called()


@pytest.mark.asyncio
async def test_duplicate_position_delta_does_not_notify(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """Repeated progress positions do not trigger duplicate listener updates."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    _active_snapshot(coordinator)
    await hass.async_block_till_done()
    coordinator._handle_websocket_message("PlaybackProgress", _progress(42))
    with patch.object(coordinator, "async_set_updated_data") as update:
        coordinator._handle_websocket_message("PlaybackProgress", _progress(42))
    update.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("ticks", [-1, "invalid", 1.5, True])
async def test_invalid_progress_ticks_do_not_change_session(
    hass: HomeAssistant,
    mock_emby_client: MagicMock,
    mock_config_entry: MagicMock,
    ticks: Any,
) -> None:
    """Only nonnegative integer ticks (not booleans) can update position."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    _active_snapshot(coordinator)
    await hass.async_block_till_done()
    before = coordinator.get_session("device-1")
    payload = _progress(42)
    payload["PositionTicks"] = ticks
    with patch.object(coordinator, "async_set_updated_data") as update:
        coordinator._handle_websocket_message("PlaybackProgress", payload)
    assert coordinator.get_session("device-1") == before
    update.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"),
    [("UserId", "other-user"), ("ItemId", "other-item"), ("DeviceId", "unknown-device")],
)
async def test_mismatched_or_unknown_progress_identity_is_ignored(
    hass: HomeAssistant,
    mock_emby_client: MagicMock,
    mock_config_entry: MagicMock,
    field: str,
    value: str,
) -> None:
    """Progress from another user/item/device cannot update the active session."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    _active_snapshot(coordinator)
    await hass.async_block_till_done()
    before = coordinator.get_session("device-1")
    _play_record(coordinator)
    payload = _progress(42)
    payload[field] = value
    with patch.object(coordinator, "async_set_updated_data") as update:
        coordinator._handle_websocket_message("PlaybackProgress", payload)
    assert coordinator.get_session("device-1") == before
    update.assert_not_called()


@pytest.mark.asyncio
async def test_mismatched_play_session_id_is_ignored(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """A session ID already bound to another item/device cannot update position."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    _active_snapshot(coordinator)
    await hass.async_block_till_done()
    before = coordinator.get_session("device-1")
    coordinator._playback_sessions["user-1:play-1"] = {
        "device_id": "device-1",
        "item_id": "other-item",
        "user_id": "user-1",
    }
    coordinator._device_index["device-1"] = {"user-1:play-1"}
    with patch.object(coordinator, "async_set_updated_data") as update:
        coordinator._handle_websocket_message("PlaybackProgress", _progress(42))
    assert coordinator.get_session("device-1") == before
    update.assert_not_called()


@pytest.mark.asyncio
async def test_unknown_play_id_cannot_replace_existing_bound_play(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """A known device/item record bound to another play ID rejects unknown IDs."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    _active_snapshot(coordinator)
    await hass.async_block_till_done()
    before = coordinator.get_session("device-1")
    _play_record(coordinator)
    payload = _progress(42)
    payload["PlaySessionId"] = "unrelated-play"
    with patch.object(coordinator, "async_set_updated_data") as update:
        coordinator._handle_websocket_message("PlaybackProgress", payload)
    assert coordinator.get_session("device-1") == before
    update.assert_not_called()


@pytest.mark.asyncio
async def test_rejected_foreign_play_id_is_not_bound_by_tracking(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """Repeated foreign play IDs remain rejected after watch-time tracking."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    _active_snapshot(coordinator)
    await hass.async_block_till_done()
    _play_record(coordinator)
    foreign = _progress(42)
    foreign["PlaySessionId"] = "foreign-play"
    coordinator._playback_sessions["user-1:device-1"] = {
        "device_id": "device-1",
        "item_id": "item-1",
        "user_id": "user-1",
    }
    coordinator._device_index["device-1"].add("user-1:device-1")

    coordinator._handle_websocket_message("PlaybackProgress", foreign)
    coordinator._handle_websocket_message("PlaybackProgress", foreign)

    assert coordinator.get_session("device-1").play_state.position_seconds == 0
    assert "user-1:foreign-play" not in coordinator._playback_sessions
    assert coordinator._playback_sessions["user-1:play-1"]["item_id"] == "item-1"

    partial = dict(foreign)
    partial.pop("ItemId")
    coordinator._handle_websocket_message("PlaybackProgress", partial)
    assert "user-1:foreign-play" not in coordinator._playback_sessions
    assert coordinator._playback_sessions["user-1:play-1"]["item_id"] == "item-1"


@pytest.mark.asyncio
async def test_equal_position_delta_protects_inflight_snapshot(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """An equal position notification is newer than an in-flight REST snapshot."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    _active_snapshot(coordinator)
    await hass.async_block_till_done()
    _play_record(coordinator)
    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed_sessions() -> list[dict[str, Any]]:
        started.set()
        await release.wait()
        return [
            _session_frame(
                NowPlayingItem={"Id": "item-1", "Name": "Test Movie", "Type": "Movie"},
                PlayState={"PositionTicks": 5 * 10_000_000, "IsPaused": False},
            )
        ]

    mock_emby_client.async_get_sessions.side_effect = delayed_sessions
    refresh = hass.async_create_task(coordinator._async_update_data())
    await started.wait()
    coordinator._handle_websocket_message("PlaybackProgress", _progress(0))
    release.set()
    result = await refresh
    assert result["device-1"].play_state.position_seconds == 0


@pytest.mark.asyncio
async def test_progress_without_tracked_playback_record_is_ignored(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """An item/device snapshot mismatch blocks an untracked session ID."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    _active_snapshot(coordinator)
    await hass.async_block_till_done()
    before = coordinator.get_session("device-1")
    coordinator._playback_sessions["user-1:old-play"] = {
        "device_id": "device-1",
        "item_id": "old-item",
        "user_id": "user-1",
    }
    coordinator._device_index["device-1"] = {"user-1:old-play"}
    payload = _progress(42)
    payload["PlaySessionId"] = "new-play"
    with patch.object(coordinator, "async_set_updated_data") as update:
        coordinator._handle_websocket_message("PlaybackProgress", payload)
    assert coordinator.get_session("device-1") == before
    update.assert_not_called()


@pytest.mark.asyncio
async def test_inflight_rest_snapshot_preserves_newer_progress_position(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """A delayed REST response cannot overwrite a newer push position."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    _active_snapshot(coordinator)
    await hass.async_block_till_done()
    _play_record(coordinator)

    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed_sessions() -> list[dict[str, Any]]:
        started.set()
        await release.wait()
        return [
            _session_frame(
                NowPlayingItem={"Id": "item-1", "Name": "Test Movie", "Type": "Movie"},
                PlayState={"PositionTicks": 5 * 10_000_000, "IsPaused": False},
            )
        ]

    mock_emby_client.async_get_sessions.side_effect = delayed_sessions
    refresh = hass.async_create_task(coordinator._async_update_data())
    await started.wait()
    coordinator._handle_websocket_message("PlaybackProgress", _progress(42))
    release.set()
    result = await refresh

    assert result["device-1"].play_state.position_seconds == 42


@pytest.mark.asyncio
async def test_inflight_delta_preserves_only_changed_device(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """A delta for device one does not roll device two back to its old position."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    second = _session_frame(
        Id="sess-2",
        DeviceId="device-2",
        DeviceName="Bedroom",
        NowPlayingItem={"Id": "item-2", "Name": "Other Movie", "Type": "Movie"},
        PlayState={"PositionTicks": 10 * 10_000_000, "IsPaused": False},
    )
    coordinator._last_sessions_push = coordinator._monotonic()
    coordinator._handle_websocket_message(
        "Sessions",
        [
            _session_frame(
                NowPlayingItem={"Id": "item-1", "Name": "Test Movie", "Type": "Movie"},
                PlayState={"PositionTicks": 0, "IsPaused": False},
            ),
            second,
        ],
    )
    await hass.async_block_till_done()
    _play_record(coordinator)

    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed_sessions() -> list[dict[str, Any]]:
        started.set()
        await release.wait()
        return [
            _session_frame(
                NowPlayingItem={"Id": "item-1", "Name": "Test Movie", "Type": "Movie"},
                PlayState={"PositionTicks": 5 * 10_000_000, "IsPaused": False},
            ),
            _session_frame(
                Id="sess-2",
                DeviceId="device-2",
                DeviceName="Bedroom",
                NowPlayingItem={"Id": "item-2", "Name": "Other Movie", "Type": "Movie"},
                PlayState={"PositionTicks": 11 * 10_000_000, "IsPaused": False},
            ),
        ]

    mock_emby_client.async_get_sessions.side_effect = delayed_sessions
    refresh = hass.async_create_task(coordinator._async_update_data())
    await started.wait()
    coordinator._handle_websocket_message("PlaybackProgress", _progress(42))
    release.set()
    result = await refresh

    assert result["device-1"].play_state.position_seconds == 42
    assert result["device-2"].play_state.position_seconds == 11


@pytest.mark.asyncio
async def test_delta_marks_inflight_reconciliation_dirty(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """A concurrent REST fetch gets one trailing refresh after local progress."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _mark_websocket_healthy(coordinator)
    _active_snapshot(coordinator)
    await hass.async_block_till_done()
    _play_record(coordinator)
    coordinator._reconcile_task = hass.async_create_task(asyncio.sleep(10))
    with patch.object(coordinator, "async_set_updated_data"):
        coordinator._handle_websocket_message("PlaybackProgress", _progress(42))
    assert coordinator._reconcile_dirty is True
    coordinator._reconcile_task.cancel()
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_unhealthy_push_does_not_apply_progress_delta(
    hass: HomeAssistant, mock_emby_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """A complete frame is ignored if there is no healthy websocket snapshot."""
    coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
    _active_snapshot(coordinator)
    await hass.async_block_till_done()
    before = coordinator.get_session("device-1")
    _play_record(coordinator)
    coordinator._websocket_enabled = True
    coordinator._last_sessions_push = None
    with (
        patch.object(coordinator, "_trigger_reconciliation") as reconcile,
        patch.object(coordinator, "async_set_updated_data") as update,
    ):
        coordinator._handle_websocket_message("PlaybackProgress", _progress(42))
    reconcile.assert_called_once()
    assert coordinator.get_session("device-1") == before
    update.assert_not_called()
