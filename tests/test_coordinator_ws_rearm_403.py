"""Regression tests for issue #403: no refresh re-arm after a WebSocket drop without listeners.

Scenario: during unload every entity listener has been removed. If the
WebSocket drops at that point, the coordinator must not arm a refresh timer,
because nothing consumes the poll result and it would fire one extra poll.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.embymedia.const import DOMAIN
from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator
from tests.ha_test_support import MockConfigEntry

SCAN_INTERVAL = 30


@pytest.mark.asyncio
async def test_ws_drop_with_no_listeners_does_not_arm_refresh(hass: HomeAssistant) -> None:
    """A WebSocket drop with zero listeners must not arm the refresh timer (#403)."""
    entry = MockConfigEntry(domain=DOMAIN, data={}, unique_id="server-403")
    entry.add_to_hass(hass)
    client = MagicMock()
    client.host = "emby.local"
    client.port = 8096
    client.api_key = "test-api-key"
    client.ssl = False

    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id="server-403",
        server_name="Emby",
        config_entry=entry,
        scan_interval=SCAN_INTERVAL,
    )
    # No listeners are registered (as during unload).
    assert not coordinator._listeners

    coordinator._handle_websocket_connection(False)

    assert coordinator._unsub_refresh is None


@pytest.mark.asyncio
async def test_ws_drop_with_listener_arms_refresh(hass: HomeAssistant) -> None:
    """A WebSocket drop with a listener still re-arms the refresh timer (#326)."""
    entry = MockConfigEntry(domain=DOMAIN, data={}, unique_id="server-403-listener")
    entry.add_to_hass(hass)
    client = MagicMock()
    client.host = "emby.local"
    client.port = 8096
    client.api_key = "test-api-key"
    client.ssl = False

    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id="server-403-listener",
        server_name="Emby",
        config_entry=entry,
        scan_interval=SCAN_INTERVAL,
    )
    try:
        # Adding the first listener already arms the timer in HA, so clear it
        # first. Otherwise the final assert would pass without the re-arm call.
        coordinator.async_add_listener(lambda: None)
        coordinator._async_unsub_refresh()
        assert coordinator._unsub_refresh is None

        with patch.object(
            coordinator,
            "_schedule_refresh",
            wraps=coordinator._schedule_refresh,
        ) as spy_schedule:
            coordinator._handle_websocket_connection(False)

        spy_schedule.assert_called_once_with()
        assert coordinator._unsub_refresh is not None
    finally:
        await coordinator.async_shutdown()
