"""Regression tests for #377: entity ids must not repeat the device name.

Home Assistant prepends the device name to ``suggested_object_id`` when it
builds an entity id. The integration must therefore return only the part that
HA does not already add, otherwise the device name appears twice.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PORT,
    CONF_SSL,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.embymedia.const import (
    CONF_PREFIX_BUTTON,
    CONF_PREFIX_MEDIA_PLAYER,
    DOMAIN,
)

from .conftest import add_coordinator_mocks


async def _setup_entry(hass: HomeAssistant, options: dict[str, bool]) -> er.EntityRegistry:
    """Set up the integration with one session and return the entity registry."""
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
    with patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_cls:
        client = mock_cls.return_value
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
                    "Client": "Emby Web",
                    "SupportsRemoteControl": True,
                    "UserId": "user-1",
                }
            ]
        )
        client.close = AsyncMock()
        add_coordinator_mocks(client)
        with patch(
            "custom_components.embymedia.coordinator.EmbyDataUpdateCoordinator.async_setup_websocket",
            new_callable=AsyncMock,
        ):
            await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
    return er.async_get(hass)


async def test_media_player_entity_id_not_doubled_with_prefix(
    hass: HomeAssistant,
) -> None:
    """Media player with prefix on has one 'emby_test_device' segment."""
    registry = await _setup_entry(hass, {CONF_PREFIX_MEDIA_PLAYER: True})
    assert registry.async_get("media_player.emby_test_device") is not None
    assert registry.async_get("media_player.emby_test_device_emby_test_device") is None


async def test_media_player_entity_id_not_doubled_without_prefix(
    hass: HomeAssistant,
) -> None:
    """Media player with prefix off has one 'test_device' segment."""
    registry = await _setup_entry(hass, {CONF_PREFIX_MEDIA_PLAYER: False})
    assert registry.async_get("media_player.test_device") is not None
    assert registry.async_get("media_player.test_device_test_device") is None


async def test_button_entity_ids_not_doubled_with_prefix(
    hass: HomeAssistant,
) -> None:
    """Server buttons with prefix on use 'emby' once, after the device name."""
    registry = await _setup_entry(hass, {CONF_PREFIX_BUTTON: True})
    assert registry.async_get("button.test_server_emby_refresh_library") is not None
    assert registry.async_get("button.test_server_emby_run_library_scan") is not None
    assert registry.async_get("button.test_server_emby_test_server_refresh_library") is None


async def test_button_entity_ids_not_doubled_without_prefix(
    hass: HomeAssistant,
) -> None:
    """Server buttons with prefix off have no device-name repetition."""
    registry = await _setup_entry(hass, {CONF_PREFIX_BUTTON: False})
    assert registry.async_get("button.test_server_refresh_library") is not None
    assert registry.async_get("button.test_server_run_library_scan") is not None
    assert registry.async_get("button.test_server_test_server_refresh_library") is None
