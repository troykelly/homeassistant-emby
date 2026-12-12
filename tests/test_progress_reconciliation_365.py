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
    from pytest_homeassistant_custom_component.common import MockConfigEntry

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

        # 20 frames inside one 2 s debounce window: the first triggers one fetch;
        # the rest are absorbed by the window timer, which has not fired yet.
        assert peak_in_flight == 1
        assert mock_emby_client.async_get_sessions.await_count == 1
        assert coordinator._reconcile_dirty is False
        assert coordinator._reconcile_task is None

        # Issue #522: release the coordinator as unload does, so no timer outlives the test.
        await coordinator.async_shutdown_websocket()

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
        assert coordinator._reconcile_dirty is False
        assert coordinator._reconcile_task is None
        assert coordinator._debounce_unsub is None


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


class _FakeClock:
    """Deterministic monotonic clock injected into the coordinator."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _with_clock(coordinator: EmbyDataUpdateCoordinator, clock: _FakeClock) -> None:
    coordinator._monotonic = clock


def _set_interval_ms(hass: HomeAssistant, entry: MockConfigEntry, interval_ms: int) -> None:
    """Register the entry with hass and set the configured WebSocket subscription interval."""
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={"websocket_interval": interval_ms})


async def _advance(hass: HomeAssistant, clock: _FakeClock, seconds: float) -> None:
    """Advance the fake monotonic clock and fire any due HA timers."""
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    clock.now += seconds
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


class TestDebouncedProgressAtLongInterval:
    """REP-1: progress with a 10 s push interval stays inside the 2 s debounce."""

    @pytest.mark.asyncio
    async def test_steady_progress_with_ten_second_interval_is_debounced(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """No fresh push and 60 s of 1 Hz progress: at most one fetch per 2 s window."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        _set_interval_ms(hass, mock_config_entry, 10_000)
        clock = _FakeClock()
        _with_clock(coordinator, clock)
        _mark_websocket_healthy(coordinator)

        for _ in range(60):
            coordinator._handle_websocket_message("PlaybackProgress", _progress(0))
            await _advance(hass, clock, 1.0)

        # 60 s elapsed with a 2 s debounce: at most one refresh per window (30) plus one.
        assert mock_emby_client.async_get_sessions.await_count <= 31

        # Issue #522: release the coordinator as unload does, so no timer outlives the test.
        await coordinator.async_shutdown_websocket()


class TestFreshnessThreshold:
    """REP-2: the freshness window derives from the configured subscription interval."""

    @pytest.mark.asyncio
    async def test_ten_second_interval_keeps_snapshot_fresh_for_twenty_seconds(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A 10 s subscription: a 12 s old snapshot is still fresh, so progress does not fetch."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        _set_interval_ms(hass, mock_config_entry, 10_000)
        clock = _FakeClock()
        _with_clock(coordinator, clock)
        _mark_websocket_healthy(coordinator)
        coordinator._handle_websocket_message("Sessions", [_session_frame()])
        await hass.async_block_till_done()
        await _advance(hass, clock, 12.0)

        coordinator._handle_websocket_message("PlaybackProgress", _progress(12))
        await hass.async_block_till_done()

        assert mock_emby_client.async_get_sessions.await_count == 0

    @pytest.mark.asyncio
    async def test_ten_second_interval_snapshot_older_than_twenty_seconds_reconciles(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A 10 s subscription: a 21 s old snapshot is stale, so progress reconciles once."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        _set_interval_ms(hass, mock_config_entry, 10_000)
        clock = _FakeClock()
        _with_clock(coordinator, clock)
        _mark_websocket_healthy(coordinator)
        coordinator._handle_websocket_message("Sessions", [_session_frame()])
        await hass.async_block_till_done()
        await _advance(hass, clock, 21.0)

        coordinator._handle_websocket_message("PlaybackProgress", _progress(21))
        await hass.async_block_till_done()

        assert mock_emby_client.async_get_sessions.await_count == 1

    @pytest.mark.asyncio
    async def test_default_interval_keeps_five_second_floor(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """The default 1.5 s subscription uses the 5 s floor: a 6 s old snapshot is stale."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        clock = _FakeClock()
        _with_clock(coordinator, clock)
        _mark_websocket_healthy(coordinator)
        coordinator._handle_websocket_message("Sessions", [_session_frame()])
        await hass.async_block_till_done()
        await _advance(hass, clock, 6.0)

        coordinator._handle_websocket_message("PlaybackProgress", _progress(6))
        await hass.async_block_till_done()

        assert mock_emby_client.async_get_sessions.await_count == 1


class TestWallClockIndependence:
    """REP-3: freshness uses a monotonic clock; a wall-clock jump cannot suppress reconciliation."""

    @pytest.mark.asyncio
    async def test_backward_wall_clock_jump_does_not_suppress_reconciliation(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A snapshot 100 s old by monotonic time reconciles even after the wall clock jumps back."""
        from datetime import datetime, timedelta
        from unittest.mock import patch

        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        clock = _FakeClock()
        _with_clock(coordinator, clock)
        _mark_websocket_healthy(coordinator)
        coordinator._handle_websocket_message("Sessions", [_session_frame()])
        await hass.async_block_till_done()
        clock.now += 100.0

        wall_now = datetime(2020, 1, 1)
        with patch("custom_components.embymedia.coordinator.datetime") as fake_dt:
            fake_dt.now.return_value = wall_now - timedelta(hours=5)
            coordinator._handle_websocket_message("PlaybackProgress", _progress(100))
            await hass.async_block_till_done()

        assert mock_emby_client.async_get_sessions.await_count == 1

    @pytest.mark.asyncio
    async def test_snapshot_stamped_in_the_future_is_treated_as_stale(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A negative age (stamp ahead of the clock) must not count as fresh."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        clock = _FakeClock()
        _with_clock(coordinator, clock)
        _mark_websocket_healthy(coordinator)
        coordinator._last_sessions_push = clock.now + 50.0

        coordinator._handle_websocket_message("PlaybackProgress", _progress(1))
        await hass.async_block_till_done()

        assert mock_emby_client.async_get_sessions.await_count == 1


class TestDebounceTrailingFlush:
    """A progress frame dropped by the 2 s window is reconciled by one trailing timer."""

    @pytest.mark.asyncio
    async def test_dropped_progress_frame_gets_one_trailing_reconciliation(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A frame inside the window is not lost: the window-end timer reconciles once."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        _set_interval_ms(hass, mock_config_entry, 10_000)
        clock = _FakeClock()
        _with_clock(coordinator, clock)
        _mark_websocket_healthy(coordinator)

        coordinator._handle_websocket_message("PlaybackProgress", _progress(0))
        await hass.async_block_till_done()
        assert mock_emby_client.async_get_sessions.await_count == 1

        coordinator._handle_websocket_message("PlaybackProgress", _progress(1))
        await hass.async_block_till_done()
        assert mock_emby_client.async_get_sessions.await_count == 1
        assert coordinator._debounce_unsub is not None

        await _advance(hass, clock, 3.0)

        assert mock_emby_client.async_get_sessions.await_count == 2
        assert coordinator._debounce_unsub is None


class TestUnloadCancelsDebounceTimer:
    """Unload while a debounced progress timer is pending leaves no trailing fetch."""

    @pytest.mark.asyncio
    async def test_shutdown_cancels_pending_debounce_timer(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A progress frame inside the window schedules a timer; unload cancels it."""
        coordinator = _make_coordinator(hass, mock_emby_client, mock_config_entry)
        _set_interval_ms(hass, mock_config_entry, 10_000)
        clock = _FakeClock()
        _with_clock(coordinator, clock)
        _mark_websocket_healthy(coordinator)

        coordinator._handle_websocket_message("PlaybackProgress", _progress(0))
        await hass.async_block_till_done()
        coordinator._handle_websocket_message("PlaybackProgress", _progress(1))
        assert coordinator._debounce_unsub is not None

        await coordinator.async_shutdown_websocket()
        assert coordinator._debounce_unsub is None
        fetches = mock_emby_client.async_get_sessions.await_count

        await _advance(hass, clock, 5.0)

        assert mock_emby_client.async_get_sessions.await_count == fetches
