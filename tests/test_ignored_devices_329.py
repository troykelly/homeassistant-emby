"""Regression tests for issue #329: the Ignored devices option must hide devices."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.embymedia.const import CONF_IGNORED_DEVICES, DOMAIN
from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator


def _session(session_id: str, device_id: str, device_name: str) -> dict[str, object]:
    return {
        "Id": session_id,
        "Client": "Emby Theater",
        "DeviceId": device_id,
        "DeviceName": device_name,
        "SupportsRemoteControl": True,
    }


@pytest.mark.asyncio
async def test_ignored_devices_two_comma_separated_names_with_spaces_are_hidden(
    hass: HomeAssistant,
) -> None:
    """Reproduce #329: 'Living Room TV, Kitchen Fire' must hide both devices."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "emby.local", "port": 8096, "api_key": "k"},
        options={CONF_IGNORED_DEVICES: "Living Room TV, Kitchen Fire"},
        unique_id="server-329",
    )
    entry.add_to_hass(hass)
    client = MagicMock()
    client.async_get_sessions = AsyncMock(
        return_value=[
            _session("s1", "dev-living", "Living Room TV"),
            _session("s2", "dev-kitchen", "Kitchen Fire"),
            _session("s3", "dev-den", "Den TV"),
        ]
    )
    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id="server-329",
        server_name="Test Server",
        config_entry=entry,  # type: ignore[arg-type]
    )

    data = await coordinator._async_update_data()

    assert "dev-living" not in data
    assert "dev-kitchen" not in data
    assert "dev-den" in data


@pytest.mark.asyncio
async def test_ignored_devices_match_is_case_insensitive(hass: HomeAssistant) -> None:
    """Device-name matching ignores case so 'living room tv' still hides the device."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "emby.local", "port": 8096, "api_key": "k"},
        options={CONF_IGNORED_DEVICES: "living room tv"},
        unique_id="server-329b",
    )
    entry.add_to_hass(hass)
    client = MagicMock()
    client.async_get_sessions = AsyncMock(
        return_value=[_session("s1", "dev-living", "Living Room TV")]
    )
    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id="server-329b",
        server_name="Test Server",
        config_entry=entry,  # type: ignore[arg-type]
    )

    data = await coordinator._async_update_data()

    assert "dev-living" not in data


@pytest.mark.asyncio
async def test_empty_ignored_devices_hides_nothing(hass: HomeAssistant) -> None:
    """With the default empty option, every remote-controllable device is kept."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "emby.local", "port": 8096, "api_key": "k"},
        options={CONF_IGNORED_DEVICES: ""},
        unique_id="server-329c",
    )
    entry.add_to_hass(hass)
    client = MagicMock()
    client.async_get_sessions = AsyncMock(
        return_value=[_session("s1", "dev-living", "Living Room TV")]
    )
    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id="server-329c",
        server_name="Test Server",
        config_entry=entry,  # type: ignore[arg-type]
    )

    data = await coordinator._async_update_data()

    assert "dev-living" in data
