"""LibraryChanged bursts must coalesce into one entry-owned flush (Issue #364).

A scan burst delivers many LibraryChanged frames. Each frame used to clear the
browse cache, invalidate every discovery coordinator, and schedule its own
5 s sleeper task. Now a frame only marks the entry dirty and arms at most one
flush timer. A flush runs once: it clears the browse cache once, invalidates
each discovery coordinator once, and requests one library refresh. A change that
arrives while that refresh is still in flight arms exactly one follow-up flush.
A continuous scan publishes within LIBRARY_FLUSH_MAX_LATENCY_SECONDS. Unload
cancels the pending flush and clears the dirty state. Other entries are
unaffected. The documented external automation event (embymedia_library_updated)
still fires once per frame and is not coalesced.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import custom_components.embymedia.coordinator as coordinator_module

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator


BURST_FRAMES = 1000
USER_IDS = ["user-1", "user-2", "user-3", "user-4", "user-5", "user-6", "user-7", "user-8"]


class _FakeClock:
    """Deterministic monotonic clock injected into the coordinator."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _library_frame(index: int) -> dict[str, Any]:
    """Build one LibraryChanged payload with a single added item."""
    return {
        "ItemsAdded": [f"item-{index}"],
        "ItemsUpdated": [],
        "ItemsRemoved": [],
        "FoldersAddedTo": [],
        "FoldersRemovedFrom": [],
    }


def _make_client() -> MagicMock:
    client = MagicMock()
    client.async_get_sessions = AsyncMock(return_value=[])
    client.async_get_server_info = AsyncMock(return_value={"Id": "server-364"})
    client.clear_browse_cache = MagicMock()
    client.host = "emby.local"
    client.port = 8096
    client.api_key = "test"
    client.ssl = False
    return client


def _make_discovery() -> MagicMock:
    """Discovery coordinator stand-in that records library invalidations."""
    discovery = MagicMock()
    discovery.on_library_changed = MagicMock()
    return discovery


def _make_entry(
    hass: HomeAssistant,
    *,
    server_id: str,
    discoveries: dict[str, MagicMock],
    library: MagicMock,
) -> MockConfigEntry:
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.embymedia.const import DOMAIN

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"Server {server_id}",
        data={"host": "emby.local", "port": 8096, "api_key": "k"},
        unique_id=server_id,
    )
    entry.add_to_hass(hass)
    runtime = MagicMock()
    runtime.library_coordinator = library
    runtime.discovery_coordinators = discoveries
    entry.runtime_data = runtime
    return entry


def _make_coordinator(
    hass: HomeAssistant,
    *,
    server_id: str = "server-364",
    discoveries: dict[str, MagicMock] | None = None,
    library: MagicMock | None = None,
) -> tuple[EmbyDataUpdateCoordinator, MagicMock, MockConfigEntry, _FakeClock]:
    from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

    if discoveries is None:
        discoveries = {uid: _make_discovery() for uid in USER_IDS}
    if library is None:
        library = MagicMock()
        library.async_request_refresh = AsyncMock()
    client = _make_client()
    entry = _make_entry(hass, server_id=server_id, discoveries=discoveries, library=library)
    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id=server_id,
        server_name=f"Server {server_id}",
        config_entry=entry,
    )
    clock = _FakeClock()
    coordinator._monotonic = clock
    return coordinator, client, entry, clock


def _pending_flush_count(coordinator: EmbyDataUpdateCoordinator) -> int:
    """Return 1 when a flush timer is armed, else 0 (at most one may exist)."""
    return 0 if coordinator._library_flush_unsub is None else 1


def _fire_armed_flush(
    coordinator: EmbyDataUpdateCoordinator, clock: _FakeClock, seconds: float
) -> None:
    """Deterministically fire the armed flush callback after advancing the clock.

    HA's loop timer is armed on the loop clock, which fire_time_changed cannot
    reach from a test. Driving the same callback the timer would run keeps the
    latency and follow-up assertions exact and deterministic.
    """
    from homeassistant.util import dt as dt_util

    clock.now += seconds
    unsub = coordinator._library_flush_unsub
    if unsub is None:
        return
    unsub()  # cancel the real HA timer so it cannot fire later
    coordinator._fire_library_flush(dt_util.utcnow())


async def _advance(hass: HomeAssistant, clock: _FakeClock, seconds: float) -> None:
    """Advance the fake monotonic clock and fire due HA timers on a shared timeline.

    HA timers are scheduled against the wall-clock time they were armed at, so the
    harness must fire against an absolute timeline that moves with the fake clock.
    """
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    clock.now += seconds
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await _settle()


async def _settle() -> None:
    """Yield to the loop so ready callbacks and tasks run.

    Never awaits hass.async_block_till_done(): on the pre-fix code each event
    leaves a real 5 s sleeper that the fake clock cannot release, so blocking on
    it would hang instead of failing.
    """
    for _ in range(10):
        await asyncio.sleep(0)


class TestBurstReplayCoalesces:
    """Acceptance 1: 1000-frame burst -> one pending wakeup, O(users) work per flush."""

    @pytest.mark.asyncio
    async def test_burst_schedules_at_most_one_wakeup(self, hass: HomeAssistant) -> None:
        """1000 LibraryChanged frames arm one flush timer, not 1000 sleeper tasks."""
        coordinator, _client, _entry, _clock = _make_coordinator(hass)

        with patch.object(hass, "async_create_task", wraps=hass.async_create_task) as spy:
            for index in range(BURST_FRAMES):
                coordinator._handle_websocket_message("LibraryChanged", _library_frame(index))
            await _settle()

        assert _pending_flush_count(coordinator) == 1
        assert spy.call_count == 0

        # Issue #522: release the coordinator as unload does, so no timer outlives the test.
        await coordinator.async_shutdown_websocket()

    @pytest.mark.asyncio
    async def test_burst_arms_one_timer_not_one_per_frame(self, hass: HomeAssistant) -> None:
        """1000 frames call async_call_later exactly once, not once per frame."""
        coordinator, _client, _entry, _clock = _make_coordinator(hass)

        with patch(
            "custom_components.embymedia.coordinator.async_call_later",
            wraps=coordinator_module.async_call_later,
        ) as arm:
            for index in range(BURST_FRAMES):
                coordinator._handle_websocket_message("LibraryChanged", _library_frame(index))
            await _settle()

        assert arm.call_count == 1

        # Issue #522: release the coordinator as unload does, so no timer outlives the test.
        await coordinator.async_shutdown_websocket()

    @pytest.mark.asyncio
    async def test_burst_clears_browse_cache_once_per_flush(self, hass: HomeAssistant) -> None:
        """1000 frames -> one browse-cache clear at flush, not 1000 clears."""
        coordinator, client, _entry, clock = _make_coordinator(hass)

        for index in range(BURST_FRAMES):
            coordinator._handle_websocket_message("LibraryChanged", _library_frame(index))
        assert client.clear_browse_cache.call_count == 0

        await _advance(hass, clock, 10.0)

        assert client.clear_browse_cache.call_count == 1

    @pytest.mark.asyncio
    async def test_burst_invalidates_each_user_once_per_flush(self, hass: HomeAssistant) -> None:
        """1000 frames over 8 users -> 8 invalidations per flush, not 8000."""
        discoveries = {uid: _make_discovery() for uid in USER_IDS}
        coordinator, _client, _entry, clock = _make_coordinator(hass, discoveries=discoveries)

        for index in range(BURST_FRAMES):
            coordinator._handle_websocket_message("LibraryChanged", _library_frame(index))
        await _advance(hass, clock, 10.0)

        total = sum(d.on_library_changed.call_count for d in discoveries.values())
        assert total == len(USER_IDS)
        for discovery in discoveries.values():
            assert discovery.on_library_changed.call_count == 1

    @pytest.mark.asyncio
    async def test_burst_requests_one_library_refresh_per_flush(self, hass: HomeAssistant) -> None:
        """The library refresh is requested once per flush, not once per frame."""
        coordinator, _client, entry, clock = _make_coordinator(hass)
        library = entry.runtime_data.library_coordinator

        for index in range(BURST_FRAMES):
            coordinator._handle_websocket_message("LibraryChanged", _library_frame(index))
        await _advance(hass, clock, 10.0)

        assert library.async_request_refresh.await_count == 1


class TestExternalEventsNotCoalesced:
    """The documented automation event still fires once per frame."""

    @pytest.mark.asyncio
    async def test_library_updated_event_fires_per_frame(self, hass: HomeAssistant) -> None:
        """embymedia_library_updated is an external automation event: never coalesced."""
        coordinator, _client, _entry, _clock = _make_coordinator(hass)
        events: list[object] = []
        loop = asyncio.get_running_loop()
        all_delivered: asyncio.Future[None] = loop.create_future()

        def _resolve_delivered() -> None:
            # Runs on the loop thread (scheduled via call_soon_threadsafe). Guard
            # so the future resolves at most once.
            if not all_delivered.done():
                all_delivered.set_result(None)

        def _on_event(event: object) -> None:
            # HA runs plain def listeners on an executor thread, so the future
            # must only be resolved from the loop thread.
            events.append(event)
            if len(events) >= 50:
                loop.call_soon_threadsafe(_resolve_delivered)

        unsub = hass.bus.async_listen("embymedia_library_updated", _on_event)
        try:
            for index in range(50):
                coordinator._handle_websocket_message("LibraryChanged", _library_frame(index))
            # Wait on the actual delivered events, not on a loop-tick budget. If the
            # 50th event never arrives, wait_for raises TimeoutError and the test fails.
            await asyncio.wait_for(all_delivered, timeout=5)
        finally:
            unsub()

        assert len(events) == 50

        # Issue #522: release the coordinator as unload does, so no timer outlives the test.
        await coordinator.async_shutdown_websocket()


class TestContinuousScanLatency:
    """Acceptance 2: a continuous scan publishes within a documented maximum latency."""

    @pytest.mark.asyncio
    async def test_continuous_scan_flushes_within_max_latency(self, hass: HomeAssistant) -> None:
        """Frames every 0.5 s for 60 s: flushes never gap beyond the documented bound.

        The flush is armed at the first dirty frame and fires at its deadline. A
        continuous scan that keeps dirtying the entry must still publish on that
        cadence, so the gap between consecutive flushes is at most the bound.
        """
        from custom_components.embymedia.coordinator import LIBRARY_FLUSH_MAX_LATENCY_SECONDS

        coordinator, client, _entry, clock = _make_coordinator(hass)
        step = 0.5
        flush_times: list[float] = []
        armed_at: float | None = None
        index = 0
        while clock.now - 1000.0 < 60.0:
            coordinator._handle_websocket_message("LibraryChanged", _library_frame(index))
            index += 1
            if armed_at is None:
                armed_at = clock.now
            clock.now += step
            if armed_at is not None and clock.now - armed_at >= LIBRARY_FLUSH_MAX_LATENCY_SECONDS:
                _fire_armed_flush(coordinator, clock, 0.0)
                flush_times.append(clock.now)
                armed_at = None
            await _settle()

        assert len(flush_times) >= 1
        gaps = [b - a for a, b in zip([1000.0, *flush_times], flush_times, strict=False)]
        assert max(gaps) <= LIBRARY_FLUSH_MAX_LATENCY_SECONDS + step
        assert client.clear_browse_cache.call_count == len(flush_times)

    def test_max_latency_is_documented_and_bounded(self) -> None:
        """The published latency bound is a finite, positive, documented constant."""
        from custom_components.embymedia.coordinator import LIBRARY_FLUSH_MAX_LATENCY_SECONDS

        assert 0 < LIBRARY_FLUSH_MAX_LATENCY_SECONDS <= 30


class TestFinalChangeNotLost:
    """A change that arrives during a flush or its refresh is never lost."""

    @pytest.mark.asyncio
    async def test_change_during_inflight_refresh_arms_exactly_one_follow_up(
        self, hass: HomeAssistant
    ) -> None:
        """While a library refresh runs, new changes arm one follow-up, not many."""
        gate = asyncio.Event()
        library = MagicMock()

        async def _blocking_refresh() -> None:
            await gate.wait()

        library.async_request_refresh = AsyncMock(side_effect=_blocking_refresh)
        discoveries = {"user-1": _make_discovery()}
        coordinator, client, _entry, clock = _make_coordinator(
            hass, discoveries=discoveries, library=library
        )

        coordinator._handle_websocket_message("LibraryChanged", _library_frame(0))
        await _advance(hass, clock, 10.0)
        assert library.async_request_refresh.await_count == 1
        assert client.clear_browse_cache.call_count == 1

        # Refresh is still in flight: frames arrive and must not wake extra work.
        for index in range(1, 200):
            coordinator._handle_websocket_message("LibraryChanged", _library_frame(index))
        assert _pending_flush_count(coordinator) == 1
        assert client.clear_browse_cache.call_count == 1

        gate.set()
        for _ in range(5):
            await _settle()
        # The refresh finished and armed exactly one follow-up flush.
        assert _pending_flush_count(coordinator) == 1
        _fire_armed_flush(coordinator, clock, 5.0)
        await _settle()
        assert client.clear_browse_cache.call_count == 2
        assert library.async_request_refresh.await_count == 2

    @pytest.mark.asyncio
    async def test_last_frame_of_burst_is_flushed(self, hass: HomeAssistant) -> None:
        """A single change after a quiet period is flushed, not dropped."""
        discoveries = {"user-1": _make_discovery()}
        coordinator, client, _entry, clock = _make_coordinator(hass, discoveries=discoveries)

        coordinator._handle_websocket_message("LibraryChanged", _library_frame(0))
        await _advance(hass, clock, 10.0)

        assert client.clear_browse_cache.call_count == 1
        assert discoveries["user-1"].on_library_changed.call_count == 1


class TestUnloadCancelsPendingFlush:
    """Unload cancels pending maintenance and leaves other entries alone."""

    @pytest.mark.asyncio
    async def test_shutdown_cancels_pending_flush_with_no_leftover_tasks(
        self, hass: HomeAssistant
    ) -> None:
        """Shutdown cancels the timer, clears dirty state and leaves no pending work."""
        discoveries = {uid: _make_discovery() for uid in USER_IDS}
        coordinator, client, entry, clock = _make_coordinator(hass, discoveries=discoveries)
        library = entry.runtime_data.library_coordinator

        for index in range(100):
            coordinator._handle_websocket_message("LibraryChanged", _library_frame(index))
        assert _pending_flush_count(coordinator) == 1

        await coordinator.async_shutdown_websocket()
        await _advance(hass, clock, 60.0)

        assert _pending_flush_count(coordinator) == 0
        assert coordinator._library_dirty_all is False
        assert client.clear_browse_cache.call_count == 0
        assert library.async_request_refresh.await_count == 0
        for discovery in discoveries.values():
            assert discovery.on_library_changed.call_count == 0

    @pytest.mark.asyncio
    async def test_other_entry_is_unaffected_by_unload(self, hass: HomeAssistant) -> None:
        """Unloading one server does not cancel or touch another server's flush."""
        coord_a, client_a, _ea, _clock_a = _make_coordinator(
            hass, server_id="server-a", discoveries={"user-1": _make_discovery()}
        )
        coord_b, client_b, _eb, clock_b = _make_coordinator(
            hass, server_id="server-b", discoveries={"user-1": _make_discovery()}
        )

        coord_a._handle_websocket_message("LibraryChanged", _library_frame(0))
        coord_b._handle_websocket_message("LibraryChanged", _library_frame(0))
        await coord_a.async_shutdown_websocket()

        assert _pending_flush_count(coord_a) == 0
        assert _pending_flush_count(coord_b) == 1

        await _advance(hass, clock_b, 10.0)
        assert client_b.clear_browse_cache.call_count == 1
        assert client_a.clear_browse_cache.call_count == 0


class TestLibraryFlushBranches:
    """Covers the in-flight, cancel-while-running and missing-library branches."""

    @pytest.mark.asyncio
    async def test_unload_cancels_in_flight_library_refresh(self, hass: HomeAssistant) -> None:
        """Unload while a refresh runs cancels that task and leaves nothing pending."""
        gate = asyncio.Event()
        library = MagicMock()

        async def _blocking_refresh() -> None:
            await gate.wait()

        library.async_request_refresh = AsyncMock(side_effect=_blocking_refresh)
        coordinator, _client, _entry, clock = _make_coordinator(
            hass, discoveries={"user-1": _make_discovery()}, library=library
        )
        coordinator._handle_websocket_message("LibraryChanged", _library_frame(0))
        _fire_armed_flush(coordinator, clock, 5.0)
        await _settle()
        refresh_task = coordinator._library_refresh_task
        assert refresh_task is not None

        await coordinator.async_shutdown_websocket()
        await _settle()

        assert refresh_task.cancelled()
        assert coordinator._library_refresh_task is None
        assert _pending_flush_count(coordinator) == 0

    @pytest.mark.asyncio
    async def test_flush_firing_during_refresh_defers_without_work(
        self, hass: HomeAssistant
    ) -> None:
        """A flush that fires while a refresh is in flight does no work and keeps dirty."""
        gate = asyncio.Event()
        library = MagicMock()

        async def _blocking_refresh() -> None:
            await gate.wait()

        library.async_request_refresh = AsyncMock(side_effect=_blocking_refresh)
        discoveries = {"user-1": _make_discovery()}
        coordinator, client, _entry, clock = _make_coordinator(
            hass, discoveries=discoveries, library=library
        )
        coordinator._handle_websocket_message("LibraryChanged", _library_frame(0))
        _fire_armed_flush(coordinator, clock, 5.0)
        await _settle()
        clears_before = client.clear_browse_cache.call_count

        coordinator._handle_websocket_message("LibraryChanged", _library_frame(1))
        refresh_task = coordinator._library_refresh_task
        assert refresh_task is not None
        assert not refresh_task.done()
        # The timer callback runs while the refresh task is still pending.
        # Issue #522: cancel the armed loop timer before driving its callback, so the
        # real timer cannot fire after the test.
        armed_flush = coordinator._library_flush_unsub
        assert armed_flush is not None
        armed_flush()
        coordinator._fire_library_flush(datetime.now(UTC))

        assert client.clear_browse_cache.call_count == clears_before
        assert discoveries["user-1"].on_library_changed.call_count == 1
        assert coordinator._library_dirty_all is True
        gate.set()
        await _settle()

        # Issue #522: release the coordinator as unload does, so no timer outlives the test.
        await coordinator.async_shutdown_websocket()

    @pytest.mark.asyncio
    async def test_refresh_without_library_coordinator_completes(self, hass: HomeAssistant) -> None:
        """A flush with no library coordinator still clears caches and finishes cleanly."""
        coordinator, client, entry, clock = _make_coordinator(
            hass, discoveries={"user-1": _make_discovery()}
        )
        entry.runtime_data.library_coordinator = None
        coordinator._handle_websocket_message("LibraryChanged", _library_frame(0))
        _fire_armed_flush(coordinator, clock, 5.0)
        await _settle()

        assert client.clear_browse_cache.call_count == 1
        task = coordinator._library_refresh_task
        for _ in range(5):
            await _settle()
        assert task is None or task.done()
        assert _pending_flush_count(coordinator) == 0


class TestStaleTimerIsNoOp:
    """A timer callback that runs with nothing dirty does no maintenance."""

    @pytest.mark.asyncio
    async def test_flush_callback_with_clean_state_does_no_work(self, hass: HomeAssistant) -> None:
        """A stale callback after the dirty state was already cleared is a no-op."""
        coordinator, client, _entry, _clock = _make_coordinator(hass)
        assert coordinator._library_dirty_all is False

        coordinator._fire_library_flush(datetime.now(UTC))

        assert client.clear_browse_cache.call_count == 0
        assert coordinator._library_refresh_task is None


class TestLatencyIncludesRefreshInFlight:
    """The documented bound is the window plus one in-flight refresh, and no more."""

    @pytest.mark.asyncio
    async def test_change_during_refresh_publishes_after_refresh_completes(
        self, hass: HomeAssistant
    ) -> None:
        """A change dirtied while a refresh runs is published once that refresh ends."""
        gate = asyncio.Event()
        library = MagicMock()

        async def _blocking_refresh() -> None:
            await gate.wait()

        library.async_request_refresh = AsyncMock(side_effect=_blocking_refresh)
        coordinator, client, _entry, clock = _make_coordinator(
            hass, discoveries={"user-1": _make_discovery()}, library=library
        )
        coordinator._handle_websocket_message("LibraryChanged", _library_frame(0))
        _fire_armed_flush(coordinator, clock, 5.0)
        await _settle()
        coordinator._handle_websocket_message("LibraryChanged", _library_frame(1))

        # Still in flight: nothing published yet beyond the first flush.
        assert client.clear_browse_cache.call_count == 1
        gate.set()
        for _ in range(5):
            await _settle()
        _fire_armed_flush(coordinator, clock, 5.0)
        await _settle()

        assert client.clear_browse_cache.call_count == 2
