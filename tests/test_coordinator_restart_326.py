"""Regression tests for issue #326: entities keep stale state after an Emby restart.

Scenario: the WebSocket is established and has become stable (polling disabled).
The Emby server goes down (the WebSocket drops and polls fail), then comes back.
Entities must receive fresh state from the next successful poll or WebSocket
connection, without a Home Assistant restart or an entry reload.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.util import dt as dt_util

from custom_components.embymedia.const import DOMAIN
from custom_components.embymedia.coordinator import (
    WEBSOCKET_STABLE_THRESHOLD,
    EmbyDataUpdateCoordinator,
)
from custom_components.embymedia.exceptions import EmbyConnectionError
from tests.ha_test_support import (
    MockConfigEntry,
    async_fire_time_changed,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

SCAN_INTERVAL = 30


def _session_payload(device_id: str, device_name: str) -> dict[str, object]:
    """Return a minimal Emby session payload that the coordinator will accept."""
    return {
        "Id": f"session-{device_id}",
        "DeviceId": device_id,
        "DeviceName": device_name,
        "Client": "Emby Web",
        "UserName": "alice",
        "SupportsRemoteControl": True,
        "PlayState": {"IsPaused": False},
    }


@pytest.mark.asyncio
async def test_polling_resumes_after_server_restart(hass: HomeAssistant) -> None:
    """Entities receive fresh state after the server goes down and comes back (#326).

    Before the fix the poll timer was never re-armed after the WebSocket
    dropped (update_interval was reassigned but no refresh was scheduled, and
    polling had been disabled with update_interval=None). Once the server
    returned, no poll ran, so the stale session snapshot was never replaced.
    """
    entry = MockConfigEntry(domain=DOMAIN, data={}, unique_id="server-326")
    entry.add_to_hass(hass)
    client = MagicMock()
    client.host = "emby.local"
    client.port = 8096
    client.api_key = "test-api-key"
    client.ssl = False

    # Server is up at first and reports one playing device.
    old_session = _session_payload("device-old", "Living Room")
    new_session = _session_payload("device-new", "Bedroom")
    client.async_get_sessions = AsyncMock(return_value=[old_session])

    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id="server-326",
        server_name="Emby",
        config_entry=entry,
        scan_interval=SCAN_INTERVAL,
    )
    try:
        # A listener is required for HA to re-arm the refresh timer after each refresh.
        coordinator.async_add_listener(lambda: None)
        await coordinator.async_refresh()
        assert coordinator.get_session("device-old") is not None

        # WebSocket connects and becomes stable, so polling is disabled.
        coordinator._handle_websocket_connection(True)
        for _ in range(WEBSOCKET_STABLE_THRESHOLD):
            coordinator._handle_websocket_message("Sessions", [])
        assert coordinator.polling_disabled is True

        # The server goes down: the WebSocket drops and polls fail.
        client.async_get_sessions = AsyncMock(side_effect=EmbyConnectionError("down"))
        coordinator._handle_websocket_connection(False)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=SCAN_INTERVAL * 2))
        await hass.async_block_till_done()

        # The server comes back with a different playback state.
        client.async_get_sessions = AsyncMock(return_value=[new_session])
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=SCAN_INTERVAL * 2))
        await hass.async_block_till_done()

        # The next successful poll must replace the stale snapshot.
        assert client.async_get_sessions.await_count >= 1
        assert coordinator.last_update_success is True
        assert coordinator.get_session("device-new") is not None
        assert coordinator.get_session("device-old") is None
    finally:
        await coordinator.async_shutdown()
