"""Regression tests for issue #344: setup honours configured polling intervals and WebSocket option.

Acceptance criteria covered:
1. An entry with nondefault server and library intervals schedules coordinators at those
   intervals, including after the entry is reloaded with new options.
2. With WebSocket disabled, no WebSocket connect or retry task is created and polling still
   updates sessions. Re-enabling WebSocket establishes exactly one connection.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SSL
from homeassistant.util import dt as dt_util

from custom_components.embymedia.const import (
    CONF_API_KEY,
    CONF_ENABLE_WEBSOCKET,
    CONF_LIBRARY_SCAN_INTERVAL,
    CONF_SCAN_INTERVAL,
    CONF_SERVER_SCAN_INTERVAL,
    CONF_VERIFY_SSL,
    DOMAIN,
)
from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator
from custom_components.embymedia.coordinator_sensors import (
    EmbyLibraryCoordinator,
    EmbyServerCoordinator,
)
from tests.ha_test_support import MockConfigEntry, async_fire_time_changed_exact

from .conftest import add_coordinator_mocks

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

WS_MODULE = "custom_components.embymedia.coordinator.EmbyWebSocket"
SESSION_PAYLOAD: dict[str, object] = {
    "Id": "session-1",
    "DeviceId": "device-1",
    "DeviceName": "Living Room",
    "Client": "Emby Theater",
    "SupportsRemoteControl": True,
}


def _make_entry(
    *,
    data_overrides: dict[str, object] | None = None,
    options: dict[str, object] | None = None,
) -> MockConfigEntry:
    """Build an Emby config entry with connection data and the given options."""
    data: dict[str, object] = {
        CONF_HOST: "emby.local",
        CONF_PORT: 8096,
        CONF_SSL: False,
        CONF_API_KEY: "test-key",
        CONF_VERIFY_SSL: True,
    }
    data.update(data_overrides or {})
    return MockConfigEntry(
        domain=DOMAIN,
        title="Issue 344 Emby",
        data=data,
        options=options or {},
        unique_id="test-server-id-12345",
        version=1,
    )


def _configure_client(client: MagicMock, server_info: dict[str, object]) -> None:
    """Configure a mocked EmbyClient so real coordinators can refresh."""
    client.async_validate_connection = AsyncMock(return_value=True)
    client.async_get_server_info = AsyncMock(return_value=server_info)
    client.async_get_sessions = AsyncMock(return_value=[])
    client.async_get_users = AsyncMock(return_value=[])
    client.close = AsyncMock()
    client.base_url = "http://emby.local:8096"
    client.api_key = "test-key"
    add_coordinator_mocks(client)


def _mock_websocket_class() -> MagicMock:
    """Return a mocked EmbyWebSocket class whose instance behaves like a connected socket."""
    websocket_class = MagicMock(name="EmbyWebSocket")
    instance = websocket_class.return_value
    instance.async_connect = AsyncMock()
    instance.async_subscribe_sessions = AsyncMock()
    instance.async_run_receive_loop = AsyncMock(return_value=None)
    instance.async_stop_reconnect_loop = AsyncMock()
    instance.async_start_reconnect_loop = AsyncMock()
    instance.async_disconnect = AsyncMock()
    instance.set_message_callback = MagicMock()
    instance.set_connection_callback = MagicMock()
    return websocket_class


def _scheduled_seconds(
    coordinator: EmbyDataUpdateCoordinator | EmbyServerCoordinator | EmbyLibraryCoordinator,
) -> float:
    """Return the scheduled polling interval of a coordinator in seconds."""
    interval = coordinator.update_interval
    assert isinstance(interval, timedelta)
    return interval.total_seconds()


class TestPollingIntervalsFromOptions:
    """Acceptance criterion 1: configured intervals reach the scheduled coordinators."""

    @pytest.mark.asyncio
    async def test_nondefault_intervals_are_scheduled(
        self,
        hass: HomeAssistant,
        mock_server_info: dict[str, object],
    ) -> None:
        """Server and library intervals from entry options are used by real coordinators."""
        entry = _make_entry(
            options={
                CONF_SCAN_INTERVAL: 30,
                CONF_SERVER_SCAN_INTERVAL: 600,
                CONF_LIBRARY_SCAN_INTERVAL: 7200,
                CONF_ENABLE_WEBSOCKET: False,
            }
        )
        entry.add_to_hass(hass)

        with patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class:
            _configure_client(mock_client_class.return_value, mock_server_info)
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

            runtime = entry.runtime_data
            assert _scheduled_seconds(runtime.session_coordinator) == 30
            assert _scheduled_seconds(runtime.server_coordinator) == 600
            assert _scheduled_seconds(runtime.library_coordinator) == 7200

    @pytest.mark.asyncio
    async def test_options_override_data_and_defaults_apply(
        self,
        hass: HomeAssistant,
        mock_server_info: dict[str, object],
    ) -> None:
        """Options win over data; a key absent from both falls back to the documented default."""
        entry = _make_entry(
            data_overrides={CONF_LIBRARY_SCAN_INTERVAL: 5400},
            options={
                CONF_SERVER_SCAN_INTERVAL: 900,
                CONF_ENABLE_WEBSOCKET: False,
            },
        )
        entry.add_to_hass(hass)

        with patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class:
            _configure_client(mock_client_class.return_value, mock_server_info)
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

            runtime = entry.runtime_data
            # Option wins for server interval.
            assert _scheduled_seconds(runtime.server_coordinator) == 900
            # Data supplies the library interval when no option is set.
            assert _scheduled_seconds(runtime.library_coordinator) == 5400
            # Session interval falls back to the documented default (10 s).
            assert _scheduled_seconds(runtime.session_coordinator) == 10

    @pytest.mark.asyncio
    async def test_reload_with_new_options_reschedules_coordinators(
        self,
        hass: HomeAssistant,
        mock_server_info: dict[str, object],
    ) -> None:
        """Changing interval options and reloading schedules the new intervals."""
        entry = _make_entry(
            options={
                CONF_SERVER_SCAN_INTERVAL: 600,
                CONF_LIBRARY_SCAN_INTERVAL: 7200,
                CONF_ENABLE_WEBSOCKET: False,
            }
        )
        entry.add_to_hass(hass)

        with patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class:
            _configure_client(mock_client_class.return_value, mock_server_info)
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
            assert _scheduled_seconds(entry.runtime_data.server_coordinator) == 600

            hass.config_entries.async_update_entry(
                entry,
                options={
                    CONF_SERVER_SCAN_INTERVAL: 900,
                    CONF_LIBRARY_SCAN_INTERVAL: 10800,
                    CONF_ENABLE_WEBSOCKET: False,
                },
            )
            # #361: the integration no longer registers an update listener, so a raw
            # options write does not reload. A real options submit reloads once via
            # the flow; perform that same reload here before asserting.
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()

            runtime = entry.runtime_data
            assert _scheduled_seconds(runtime.server_coordinator) == 900
            assert _scheduled_seconds(runtime.library_coordinator) == 10800


class TestWebSocketOption:
    """Acceptance criterion 2: the enable option controls the WebSocket connection."""

    @pytest.mark.asyncio
    async def test_disabled_websocket_creates_no_connection_and_polling_updates(
        self,
        hass: HomeAssistant,
        mock_server_info: dict[str, object],
    ) -> None:
        """Disabled WebSocket: no connect or retry task; polling still refreshes sessions."""
        entry = _make_entry(options={CONF_ENABLE_WEBSOCKET: False, CONF_SCAN_INTERVAL: 15})
        entry.add_to_hass(hass)
        websocket_class = _mock_websocket_class()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(WS_MODULE, websocket_class),
        ):
            client = mock_client_class.return_value
            _configure_client(client, mock_server_info)
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

            websocket_class.assert_not_called()
            assert entry.runtime_data.session_coordinator._websocket is None
            assert entry.runtime_data.session_coordinator._websocket_receive_task is None
            assert _scheduled_seconds(entry.runtime_data.session_coordinator) == 15

            # Polling still updates sessions without WebSocket.
            client.async_get_sessions = AsyncMock(return_value=[SESSION_PAYLOAD])
            async_fire_time_changed_exact(hass, dt_util.utcnow() + timedelta(seconds=16))
            await hass.async_block_till_done()

            assert "device-1" in entry.runtime_data.session_coordinator.data
            client.async_get_sessions.assert_awaited_once()
            websocket_class.assert_not_called()
            coordinator = entry.runtime_data.session_coordinator
            library = entry.runtime_data.library_coordinator
            assert await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()
            assert coordinator._unsub_refresh is None
            assert library._unsub_refresh is None
            async_fire_time_changed_exact(hass, dt_util.utcnow() + timedelta(seconds=22000))
            await hass.async_block_till_done()
            client.async_get_sessions.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reenabling_websocket_establishes_exactly_one_connection(
        self,
        hass: HomeAssistant,
        mock_server_info: dict[str, object],
    ) -> None:
        """Enabling WebSocket after setup connects exactly once; no duplicate connections."""
        entry = _make_entry(options={CONF_ENABLE_WEBSOCKET: False})
        entry.add_to_hass(hass)
        websocket_class = _mock_websocket_class()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(WS_MODULE, websocket_class),
        ):
            _configure_client(mock_client_class.return_value, mock_server_info)
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
            websocket_class.assert_not_called()

            hass.config_entries.async_update_entry(entry, options={CONF_ENABLE_WEBSOCKET: True})
            # #361: no update listener; perform the reload a real options submit performs.
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()

            websocket_class.assert_called_once()
            instance = websocket_class.return_value
            instance.async_connect.assert_awaited_once()
            instance.async_subscribe_sessions.assert_awaited_once()
            instance.async_start_reconnect_loop.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_enabled_websocket_connects_during_setup(
        self,
        hass: HomeAssistant,
        mock_server_info: dict[str, object],
    ) -> None:
        """Default (enabled) option still connects exactly once during setup."""
        entry = _make_entry()
        entry.add_to_hass(hass)
        websocket_class = _mock_websocket_class()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(WS_MODULE, websocket_class),
        ):
            _configure_client(mock_client_class.return_value, mock_server_info)
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

            websocket_class.assert_called_once()
            websocket_class.return_value.async_connect.assert_awaited_once()
