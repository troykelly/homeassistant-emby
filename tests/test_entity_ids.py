"""Pin user-visible entity IDs produced by real Home Assistant setup.

Existing installs depend on these entity IDs. Home Assistant prepends the
device name itself, so the integration must not add it again via
suggested_object_id (regression guard for the doubled-prefix bug).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SSL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.embymedia.const import (
    CONF_API_KEY,
    CONF_PREFIX_BUTTON,
    CONF_PREFIX_MEDIA_PLAYER,
    CONF_VERIFY_SSL,
    DOMAIN,
)

from .conftest import add_coordinator_mocks


def _session_client(client: MagicMock) -> None:
    """Configure the mock client with one remote-controllable session."""
    client.async_validate_connection = AsyncMock(return_value=True)
    client.async_get_server_info = AsyncMock(
        return_value={
            "Id": "test-server-id",
            "ServerName": "Test Server",
            "Version": "4.9.2.0",
        }
    )
    client.async_get_sessions = AsyncMock(
        return_value=[
            {
                "Id": "session-1",
                "DeviceId": "device-1",
                "DeviceName": "Test Device",
                "Client": "Emby Android",
                "SupportsRemoteControl": True,
                "UserId": "user-1",
            }
        ]
    )
    client.close = AsyncMock()
    add_coordinator_mocks(client)


async def _setup_entry(hass: HomeAssistant, options: dict[str, bool]) -> er.EntityRegistry:
    """Set up the integration with the given options and return the registry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "emby.local",
            CONF_PORT: 8096,
            CONF_SSL: False,
            CONF_API_KEY: "test-api-key",
            CONF_VERIFY_SSL: True,
        },
        options=options,
        unique_id="test-server-id",
    )
    entry.add_to_hass(hass)

    with patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class:
        _session_client(mock_client_class.return_value)
        with patch(
            "custom_components.embymedia.coordinator.EmbyDataUpdateCoordinator.async_setup_websocket",
            new_callable=AsyncMock,
        ):
            await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

    return er.async_get(hass)


class TestUserVisibleEntityIds:
    """Entity IDs must match what existing installs already have."""

    @pytest.mark.asyncio
    async def test_media_player_entity_id_with_prefix_enabled(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Media player keeps media_player.emby_<device> when prefix is on."""
        registry = await _setup_entry(hass, {CONF_PREFIX_MEDIA_PLAYER: True})

        assert registry.async_get_entity_id("media_player", DOMAIN, "test-server-id_device-1") == (
            "media_player.emby_test_device"
        )

    @pytest.mark.asyncio
    async def test_media_player_entity_id_with_prefix_disabled(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Media player keeps media_player.<device> when prefix is off."""
        registry = await _setup_entry(hass, {CONF_PREFIX_MEDIA_PLAYER: False})

        assert registry.async_get_entity_id("media_player", DOMAIN, "test-server-id_device-1") == (
            "media_player.test_device"
        )

    @pytest.mark.asyncio
    async def test_button_entity_ids_with_prefix_enabled(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Buttons keep their existing entity IDs when prefix is on."""
        registry = await _setup_entry(hass, {CONF_PREFIX_BUTTON: True})

        assert registry.async_get_entity_id("button", DOMAIN, "test-server-id_refresh_library") == (
            "button.test_server_emby_refresh_library"
        )
        assert registry.async_get_entity_id(
            "button", DOMAIN, "test-server-id_run_library_scan"
        ) == ("button.test_server_emby_run_library_scan")

    @pytest.mark.asyncio
    async def test_button_entity_ids_with_prefix_disabled(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Buttons keep their existing entity IDs when prefix is off."""
        registry = await _setup_entry(hass, {CONF_PREFIX_BUTTON: False})

        assert registry.async_get_entity_id("button", DOMAIN, "test-server-id_refresh_library") == (
            "button.test_server_refresh_library"
        )
        assert registry.async_get_entity_id(
            "button", DOMAIN, "test-server-id_run_library_scan"
        ) == ("button.test_server_run_library_scan")
