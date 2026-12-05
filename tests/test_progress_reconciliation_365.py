"""Progress frames must not drive full REST refreshes while push is healthy (Issue #365).

A healthy WebSocket with a fresh Sessions snapshot already carries the state a
PlaybackProgress frame would trigger a REST refresh for. Progress must update
tracking only. When the snapshot is absent or stale, progress reconciles through
a single in-flight gate with at most one trailing refresh. Unload cancels pending
work. Playback start/stop events are unchanged (Issue #285).
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator


EMBY_TICKS_PER_SECOND = 10_000_000
REPLAY_PAIRS = 40


def _session_frame(**overrides: Any) -> dict[str, Any]:
    """Build a raw Emby session frame for a healthy, remote-controllable client."""
    frame: dict[str, Any] = {
        "Id": "sess-1",
        "DeviceId": "device-1",
        "DeviceName": "Living Room",
        "Client": "Emby Theater",
        "ApplicationVersion": "4.8.0",
        "SupportsRemoteControl": True,
        "UserId": "user-1",
        "UserName": "alice",
        "SupportedCommands": ["SetVolume", "Mute"],
    }
    frame.update(overrides)
    return frame


def _progress(position_seconds: int) -> dict[str, Any]:
    """Build a PlaybackProgress payload for the active session."""
    return {
        "UserId": "user-1",
        "UserName": "alice",
        "PlaySessionId": "play-1",
        "DeviceId": "device-1",
        "ItemId": "item-1",
        "ItemName": "Test Movie",
        "PositionTicks": position_seconds * EMBY_TICKS_PER_SECOND,
        "PlayState": {"PositionTicks": position_seconds * EMBY_TICKS_PER_SECOND},
    }


def _make_coordinator(
    hass: HomeAssistant,
    mock_emby_client: MagicMock,
    mock_config_entry: MagicMock,
) -> EmbyDataUpdateCoordinator:
    from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

    mock_emby_client.async_get_sessions = AsyncMock(return_value=[_session_frame()])
    return EmbyDataUpdateCoordinator(
        hass=hass,
        client=mock_emby_client,
        server_id="server-365",
        server_name="Test Server",
        config_entry=mock_config_entry,
    )


def _mark_websocket_healthy(coordinator: EmbyDataUpdateCoordinator) -> None:
    """Simulate a connected, subscribed WebSocket."""
    websocket = MagicMock()
    websocket.async_stop_reconnect_loop = AsyncMock()
    coordinator._websocket = websocket
    coordinator._websocket_enabled = True


def _register_device_entity(hass: HomeAssistant, coordinator: EmbyDataUpdateCoordinator) -> None:
    """Register the media_player entity that the coordinator resolves events against."""
    from homeassistant.helpers import entity_registry as er

    from custom_components.embymedia.const import DOMAIN

    registry = er.async_get(hass)
    registry.async_get_or_create(
        "media_player",
        DOMAIN,
        f"{coordinator.server_id}_device-1",
        suggested_object_id="living_room",
    )


class TestHealthyPushSkipsRestRefresh:
    """Acceptance 1: a healthy mixed Sessions/progress replay causes no progress-driven REST fetch."""

    @pytest.mark.asyncio
    async def test_mixed_replay_makes_no_rest_fetch_and_schedules_no_task(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """40 Sessions + 40 PlaybackProgress frames: zero REST fetches, zero tasks."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        _mark_websocket_healthy(coordinator)
        coordinator._handle_websocket_message("Sessions", [_session_frame()])
        await hass.async_block_till_done()
        fetches_before = mock_emby_client.async_get_sessions.await_count

        with patch.object(hass, "async_create_task", wraps=hass.async_create_task) as spy:
            for position in range(REPLAY_PAIRS):
                coordinator._handle_websocket_message("Sessions", [_session_frame()])
                coordinator._handle_websocket_message("PlaybackProgress", _progress(position))
            await hass.async_block_till_done()

        assert mock_emby_client.async_get_sessions.await_count == fetches_before
        assert spy.call_count == 0

    @pytest.mark.asyncio
    async def test_progress_still_tracks_watch_time_when_push_is_healthy(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Progress updates watch time from pushed data without any REST call."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        _mark_websocket_healthy(coordinator)
        coordinator._handle_websocket_message("Sessions", [_session_frame()])
        await hass.async_block_till_done()
        coordinator._handle_websocket_message("PlaybackProgress", _progress(0))
        coordinator._handle_websocket_message("PlaybackProgress", _progress(30))
        await hass.async_block_till_done()

        assert coordinator.get_user_watch_time("user-1") == 30


class TestBoundedReconciliation:
    """Acceptance 2: a delayed or absent snapshot yields one bounded reconciliation."""

    @pytest.mark.asyncio
    async def test_stale_snapshot_progress_never_overlaps_rest_fetches(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Progress with no fresh snapshot keeps at most one REST fetch in flight."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        in_flight = 0
        peak_in_flight = 0
        release = asyncio.Event()

        async def _slow_sessions() -> list[dict[str, Any]]:
            nonlocal in_flight, peak_in_flight
            in_flight += 1
            peak_in_flight = max(peak_in_flight, in_flight)
            try:
                await release.wait()
            finally:
                in_flight -= 1
            return [_session_frame()]

        mock_emby_client.async_get_sessions = AsyncMock(side_effect=_slow_sessions)

        for position in range(20):
            coordinator._handle_websocket_message("PlaybackProgress", _progress(position))
            await asyncio.sleep(0)
        release.set()
        await hass.async_block_till_done()

        assert peak_in_flight == 1
        assert mock_emby_client.async_get_sessions.await_count <= 2

    @pytest.mark.asyncio
    async def test_burst_over_debounce_window_coalesces_to_one_trailing_refresh(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Progress arriving while a slow refresh runs yields one trailing fetch, not a queue."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        in_flight = 0
        peak_in_flight = 0
        release = asyncio.Event()

        async def _slow_sessions() -> list[dict[str, Any]]:
            nonlocal in_flight, peak_in_flight
            in_flight += 1
            peak_in_flight = max(peak_in_flight, in_flight)
            try:
                await release.wait()
            finally:
                in_flight -= 1
            return [_session_frame()]

        mock_emby_client.async_get_sessions = AsyncMock(side_effect=_slow_sessions)

        coordinator._handle_websocket_message("PlaybackProgress", _progress(0))
        await asyncio.sleep(0)
        # Each later frame arrives after the 2-second debounce window has passed.
        for position in range(1, 6):
            coordinator._last_websocket_refresh = None
            coordinator._handle_websocket_message("PlaybackProgress", _progress(position))
            await asyncio.sleep(0)
        release.set()
        await hass.async_block_till_done()

        assert peak_in_flight == 1
        assert mock_emby_client.async_get_sessions.await_count == 2


class TestUnloadCancelsPendingWork:
    """Unload with pending reconciliation work leaves no fetch or task behind."""

    @pytest.mark.asyncio
    async def test_shutdown_cancels_pending_reconciliation(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A progress burst queued behind a slow fetch makes no fetch after shutdown."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        _mark_websocket_healthy(coordinator)
        release = asyncio.Event()

        async def _slow_sessions() -> list[dict[str, Any]]:
            await release.wait()
            return [_session_frame()]

        mock_emby_client.async_get_sessions = AsyncMock(side_effect=_slow_sessions)
        for position in range(5):
            coordinator._last_websocket_refresh = None
            coordinator._handle_websocket_message("PlaybackProgress", _progress(position))
            await asyncio.sleep(0)

        await coordinator.async_shutdown_websocket()
        fetches_at_unload = mock_emby_client.async_get_sessions.await_count
        release.set()
        await hass.async_block_till_done()

        assert mock_emby_client.async_get_sessions.await_count == fetches_at_unload


class TestPlaybackEventsUnchanged:
    """Start/stop automations keep firing from pushed frames (Issue #285)."""

    @pytest.mark.asyncio
    async def test_playback_started_and_stopped_events_still_fire(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Playback start and stop reach the bus while push is healthy."""
        from pytest_homeassistant_custom_component.common import async_capture_events

        from custom_components.embymedia.const import DOMAIN

        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        _mark_websocket_healthy(coordinator)
        _register_device_entity(hass, coordinator)
        coordinator._process_sessions_data([_session_frame()])
        events = async_capture_events(hass, f"{DOMAIN}_event")

        playing = _session_frame(
            NowPlayingItem={"Id": "item-1", "Name": "Test Movie", "Type": "Movie"},
            PlayState={"PositionTicks": 0, "IsPaused": False},
        )
        coordinator._handle_websocket_message("Sessions", [playing])
        coordinator._handle_websocket_message("Sessions", [_session_frame()])
        await hass.async_block_till_done()

        types = [event.data.get("type") for event in events]
        assert "playback_started" in types
        assert "playback_stopped" in types
