"""Tests for per-server artwork policy configuration (#494)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
from homeassistant.setup import async_setup_component

from custom_components.embymedia import CONFIG_SCHEMA, async_setup
from custom_components.embymedia.artwork_policy import ArtworkPolicy, get_artwork_policy
from custom_components.embymedia.const import DOMAIN
from tests.ha_test_support import MockConfigEntry

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


async def test_policy_only_loads_without_import(hass: HomeAssistant) -> None:
    """UI-configured servers can use separate YAML policies with exact IDs."""
    config = CONFIG_SCHEMA(
        {
            DOMAIN: {
                "artwork_access": {
                    "Server_0123": {
                        "allow_unmapped_users": False,
                        "allow_shared_urls": False,
                        "profiles": {"HA_0123": "Emby-0456", "0000": "0001"},
                    },
                    "other-server": {},
                }
            },
            "another_integration": {},
        }
    )
    with patch.object(hass.config_entries.flow, "async_init", new_callable=AsyncMock) as flow:
        assert await async_setup(hass, config)
    flow.assert_not_called()
    assert get_artwork_policy(hass, "Server_0123") == ArtworkPolicy(
        allow_unmapped_users=False,
        allow_shared_urls=False,
        profiles={"HA_0123": "Emby-0456", "0000": "0001"},
    )
    assert get_artwork_policy(hass, "other-server") == ArtworkPolicy()
    assert get_artwork_policy(hass, "server_0123") is None


async def test_policy_coexists_with_legacy_import(hass: HomeAssistant) -> None:
    """Send only the usual settings to the config-flow import."""
    legacy_config = {"host": "emby.local", "api_key": "local-test-key", "port": 8097}
    config = CONFIG_SCHEMA(
        {DOMAIN: {**legacy_config, "artwork_access": {"server": {"allow_shared_urls": False}}}}
    )
    with patch.object(hass.config_entries.flow, "async_init", new_callable=AsyncMock) as flow:
        assert await async_setup(hass, config)
    flow.assert_awaited_once_with(
        DOMAIN, context={"source": "import"}, data=CONFIG_SCHEMA({DOMAIN: legacy_config})[DOMAIN]
    )
    assert get_artwork_policy(hass, "server") == ArtworkPolicy(allow_shared_urls=False)


async def test_without_policy(hass: HomeAssistant) -> None:
    """No configuration produces no policy; an empty server mapping is also valid."""
    config = CONFIG_SCHEMA({DOMAIN: {"artwork_access": {}}})
    assert await async_setup(hass, {})
    assert get_artwork_policy(hass, "server") is None
    assert await async_setup(hass, config)
    assert get_artwork_policy(hass, "server") is None


async def test_invalid_policy_prevents_existing_entry_setup(hass: HomeAssistant) -> None:
    """Core must not start the integration using permissive defaults on invalid YAML."""
    MockConfigEntry(domain=DOMAIN, unique_id="server").add_to_hass(hass)
    with patch("custom_components.embymedia.async_setup_entry", new_callable=AsyncMock) as setup:
        assert not await async_setup_component(
            hass, DOMAIN, {DOMAIN: {"artwork_access": {"server": {"allow_shared_urls": "no"}}}}
        )
    setup.assert_not_called()
    assert get_artwork_policy(hass, "server") is None


async def test_core_loads_policy_before_existing_entry(hass: HomeAssistant) -> None:
    """The policy must be available when a UI-configured entry loads."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id="server")
    entry.add_to_hass(hass)

    async def check_policy(hass: HomeAssistant, _entry: MockConfigEntry) -> bool:
        assert get_artwork_policy(hass, "server") == ArtworkPolicy(allow_shared_urls=False)
        return True

    with patch("custom_components.embymedia.async_setup_entry", side_effect=check_policy) as setup:
        assert await async_setup_component(
            hass, DOMAIN, {DOMAIN: {"artwork_access": {"server": {"allow_shared_urls": False}}}}
        )
    setup.assert_awaited_once_with(hass, entry)


@pytest.mark.parametrize(
    "legacy_fields",
    [{"host": "emby.local"}, {"api_key": "key"}, {"port": 8096}, {"typo": True}],
)
def test_only_artwork_access_can_omit_legacy_fields(legacy_fields: dict[str, object]) -> None:
    """A policy cannot turn partial or unknown connection settings into valid YAML."""
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: {"artwork_access": {}, **legacy_fields}})


@pytest.mark.parametrize(
    "policy",
    [
        None,
        [],
        "server",
        {"server": None},
        {"server": []},
        {"server": {"allow_unmaped_users": False}},
        {"server": {"allow_shared_urls": "false"}},
        {"server": {"allow_unmapped_users": 0}},
        {"server": {"profiles": None}},
        {"server": {"profiles": [{"ha": "emby"}]}},
    ],
)
def test_reject_malformed_policy_in_both_modes(policy: object) -> None:
    """Do not accept partial policies, typoed keys or coerced boolean values."""
    for legacy_fields in ({}, {"host": "emby.local", "api_key": "key"}):
        with pytest.raises(vol.Invalid):
            CONFIG_SCHEMA({DOMAIN: {**legacy_fields, "artwork_access": policy}})


@pytest.mark.parametrize(
    "bad_id", ["", " ", "ha ", "a/b", "a\\b", "..", "%2f", "?a", "a\n", "a" * 129, 123, True, None]
)
def test_reject_unsafe_ids_in_all_positions(bad_id: str | int | None) -> None:
    """Invalid identifiers must be rejected rather than normalized or discarded."""
    for policy in (
        {bad_id: {}},
        {"server": {"profiles": {bad_id: "profile"}}},
        {"server": {"profiles": {"user": bad_id}}},
    ):
        with pytest.raises(vol.Invalid):
            CONFIG_SCHEMA({DOMAIN: {"artwork_access": policy}})
