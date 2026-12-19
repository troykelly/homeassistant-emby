"""Check actual HA coordinator timers when WebSocket health changes (#591)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from homeassistant.util import dt as dt_util

from custom_components.embymedia.coordinator_sensors import EmbyLibraryCoordinator
from custom_components.embymedia.exceptions import EmbyConnectionError, EmbyError
from tests.ha_test_support import async_fire_time_changed_exact
from tests.test_websocket_recovery_592 import _coordinator, _session

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


async def _advance(hass: HomeAssistant, seconds: int) -> None:
    """Run real scheduled callbacks due in the next interval."""
    async_fire_time_changed_exact(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def test_library_reschedules_both_directions(hass: HomeAssistant) -> None:
    """Extend and restore the actual library timer without duplicating callbacks."""
    sessions = _coordinator(hass)
    library = EmbyLibraryCoordinator(hass, sessions.client, "server", sessions.config_entry, 60)
    sessions.config_entry.runtime_data = SimpleNamespace(library_coordinator=library)
    library._async_update_data = AsyncMock(return_value={})
    unsub = library.async_add_listener(lambda: None)
    try:
        await library.async_refresh()
        library._async_update_data.reset_mock()
        sessions._handle_websocket_connection(True)
        await _advance(hass, 70)
        library._async_update_data.assert_not_awaited()
        await _advance(hass, 21602)
        library._async_update_data.assert_awaited_once()
        library._async_update_data.reset_mock()
        sessions._handle_websocket_connection(False)
        timer = library._unsub_refresh
        sessions._handle_websocket_connection(False)
        assert library._unsub_refresh is timer
        await _advance(hass, 70)
        library._async_update_data.assert_awaited_once()
        unsub()
        await library.async_shutdown()
        sessions._handle_websocket_connection(True)
        sessions._handle_websocket_connection(False)
        assert library._unsub_refresh is None
        await _advance(hass, 22000)
        library._async_update_data.assert_awaited_once()
    finally:
        await sessions.async_shutdown_websocket()
        await sessions.async_shutdown()
        await library.async_shutdown()


@pytest.mark.parametrize("fault", ["disconnect", "ping", "api-error", "expiry"])
async def test_session_timer_suppression_and_recovery(hass: HomeAssistant, fault: str) -> None:
    """Cancel scheduled REST on stability; resume exactly one poll after failure."""
    coordinator = _coordinator(hass)
    client = coordinator.client
    unsub = coordinator.async_add_listener(lambda: None)
    try:
        await coordinator.async_refresh()
        client.async_get_sessions.reset_mock()
        coordinator._handle_websocket_connection(True)
        now = coordinator._monotonic()
        coordinator._monotonic = lambda: now
        for _ in range(coordinator.WEBSOCKET_STABLE_THRESHOLD):
            coordinator._handle_websocket_message("Sessions", [])
        assert coordinator._unsub_refresh is None
        if fault == "disconnect":
            coordinator._handle_websocket_connection(False)
        elif fault == "expiry":
            coordinator._monotonic = lambda: now + coordinator._push_freshness_seconds() + 1
            await _advance(hass, 10)
            client.async_get_sessions.assert_not_awaited()
        else:
            error = EmbyConnectionError("down") if fault == "ping" else EmbyError("down")
            client.async_ping.side_effect = error
            await coordinator.async_health_check()
        assert coordinator._unsub_refresh is not None
        timer = coordinator._unsub_refresh
        # Repeated disconnect notification must not postpone a pending fallback poll.
        coordinator._handle_websocket_connection(False)
        assert coordinator._unsub_refresh is timer
        client.async_get_sessions.return_value = [_session("rest")]
        await _advance(hass, 12)
        client.async_get_sessions.assert_awaited_once()
        assert coordinator.get_session("rest") is not None
        assert coordinator._unsub_refresh is not None
        unsub()
        await coordinator.async_shutdown_websocket()
        await coordinator.async_shutdown()
        assert coordinator._unsub_refresh is None
        await _advance(hass, 100)
        client.async_get_sessions.assert_awaited_once()
    finally:
        await coordinator.async_shutdown_websocket()
        await coordinator.async_shutdown()


@pytest.mark.parametrize("family", ["session", "library"])
async def test_refresh_finishing_after_shutdown_does_not_rearm(
    hass: HomeAssistant, family: str
) -> None:
    """Even an outstanding Core refresh cannot recreate a canceled timer."""
    sessions = _coordinator(hass)
    if family == "library":
        coordinator = EmbyLibraryCoordinator(
            hass, sessions.client, "server", sessions.config_entry, 60
        )
    else:
        coordinator = sessions
    started = asyncio.Event()
    release = asyncio.Event()

    async def update() -> dict[str, object]:
        started.set()
        await release.wait()
        return {}

    coordinator._async_update_data = AsyncMock(side_effect=update)
    unsub = coordinator.async_add_listener(lambda: None)
    try:
        refresh = hass.async_create_task(coordinator.async_refresh())
        await started.wait()
        await coordinator.async_shutdown()
        release.set()
        await refresh
        assert coordinator._unsub_refresh is None
        await _advance(hass, 22000)
        coordinator._async_update_data.assert_awaited_once()
    finally:
        release.set()
        unsub()
        await coordinator.async_shutdown()
        await sessions.async_shutdown()
