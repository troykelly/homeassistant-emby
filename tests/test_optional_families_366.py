"""Tests for fetching optional sensor families only for enabled consumers (#366).

Acceptance (1): with only next-up enabled for user A (including image-only
consumers), no discovery fetches for other users or unrelated categories.
Enabling another family fetches it once and populates it.

Acceptance (2): with plugin/device/activity entities disabled, their endpoints
are not polled; two enabled consumers of the same family share one fetch.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.helpers import entity_registry as er

from custom_components.embymedia.const import DOMAIN
from custom_components.embymedia.coordinator_discovery import EmbyDiscoveryCoordinator
from custom_components.embymedia.coordinator_sensors import EmbyServerCoordinator
from custom_components.embymedia.families import (
    DISCOVERY_CONSUMER_SUFFIXES,
    SERVER_CONSUMER_SUFFIXES,
    DiscoveryFamily,
    ServerFamily,
    enabled_discovery_families,
    enabled_server_families,
)
from tests.ha_test_support import MockConfigEntry

from .conftest import (
    create_mock_library_coordinator,
    create_mock_server_coordinator,
    create_mock_session_coordinator,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

SERVER_ID = "srv1"
USER_ID = "userA"
ALL_SERVER_FAMILIES = frozenset(ServerFamily)
ALL_DISCOVERY_FAMILIES = frozenset(DiscoveryFamily)


@pytest.fixture
def server_client() -> MagicMock:
    """Client whose server-refresh leaf endpoints all succeed and count calls."""
    client = MagicMock()
    client.async_get_server_info = AsyncMock(return_value={"Version": "4.9.2.0"})
    client.async_get_scheduled_tasks = AsyncMock(return_value=[])
    client.async_get_live_tv_info = AsyncMock(
        return_value={"IsEnabled": True, "TunerCount": 2, "ActiveRecordingCount": 0}
    )
    client.async_get_timers = AsyncMock(return_value=[])
    client.async_get_series_timers = AsyncMock(return_value=[])
    client.async_get_recording_count = AsyncMock(return_value=0)
    client.async_get_activity_log = AsyncMock(return_value={"Items": [], "TotalRecordCount": 0})
    client.async_get_devices = AsyncMock(return_value={"Items": []})
    client.async_get_plugins = AsyncMock(return_value=[])
    return client


@pytest.fixture
def discovery_client() -> MagicMock:
    """Client whose discovery leaf endpoints all succeed and count calls."""
    client = MagicMock()
    client.async_get_next_up = AsyncMock(return_value=[])
    client.async_get_resumable_items = AsyncMock(return_value=[])
    client.async_get_latest_media = AsyncMock(return_value=[])
    client.async_get_suggestions = AsyncMock(return_value=[])

    async def item_count(*, user_id: str, filters: str) -> int:
        return {"IsFavorite": 3, "IsPlayed": 4, "IsResumable": 5}[filters]

    client.async_get_user_item_count = AsyncMock(side_effect=item_count)
    client.async_get_playlist_count = AsyncMock(return_value=6)
    return client


def _entry() -> MagicMock:
    entry = MagicMock()
    entry.options = {}
    return entry


def _server(
    client: MagicMock, families: frozenset[ServerFamily] | None = None
) -> EmbyServerCoordinator:
    return EmbyServerCoordinator(
        hass=MagicMock(),
        client=client,
        server_id=SERVER_ID,
        server_name="Test",
        config_entry=_entry(),
        scan_interval=300,
        families=families,
    )


def _discovery(
    client: MagicMock, families: frozenset[DiscoveryFamily] | None = None
) -> EmbyDiscoveryCoordinator:
    return EmbyDiscoveryCoordinator(
        hass=MagicMock(),
        client=client,
        server_id=SERVER_ID,
        config_entry=_entry(),
        user_id=USER_ID,
        scan_interval=900,
        families=families,
    )


def _server_leaf_calls(client: MagicMock) -> dict[str, int]:
    return {
        "tasks": client.async_get_scheduled_tasks.await_count,
        "live_tv": client.async_get_live_tv_info.await_count,
        "activity": client.async_get_activity_log.await_count,
        "devices": client.async_get_devices.await_count,
        "plugins": client.async_get_plugins.await_count,
    }


def _discovery_leaf_calls(client: MagicMock) -> dict[str, int]:
    return {
        "next_up": client.async_get_next_up.await_count,
        "continue_watching": client.async_get_resumable_items.await_count,
        "recently_added": client.async_get_latest_media.await_count,
        "suggestions": client.async_get_suggestions.await_count,
        "user_counts": client.async_get_playlist_count.await_count,
    }


class TestServerFamilyFetchGating:
    """Acceptance (2): optional server families are skipped without consumers."""

    async def test_only_tasks_family_fetches_tasks_and_skips_others(
        self, server_client: MagicMock
    ) -> None:
        """With only the tasks family requested, no other optional endpoint is polled."""
        coordinator = _server(server_client, frozenset({ServerFamily.TASKS}))

        await coordinator._async_update_data()

        assert _server_leaf_calls(server_client) == {
            "tasks": 1,
            "live_tv": 0,
            "activity": 0,
            "devices": 0,
            "plugins": 0,
        }
        # Server info is always required for version and restart/update state.
        assert server_client.async_get_server_info.await_count == 1

    async def test_disabled_plugin_device_activity_consumers_are_not_polled(
        self, server_client: MagicMock
    ) -> None:
        """Plugin, device and activity families are absent when their consumers are disabled."""
        families = frozenset({ServerFamily.TASKS, ServerFamily.LIVE_TV})
        coordinator = _server(server_client, families)

        data = await coordinator._async_update_data()

        calls = _server_leaf_calls(server_client)
        assert calls["plugins"] == 0
        assert calls["devices"] == 0
        assert calls["activity"] == 0
        assert calls["tasks"] == 1
        assert calls["live_tv"] == 1
        assert data["plugins"] == []
        assert data["devices"] == []
        assert data["recent_activities"] == []

    async def test_disabled_tasks_consumers_are_not_polled(self, server_client: MagicMock) -> None:
        """With running-tasks and library-scan disabled, the tasks endpoint is not polled."""
        families = frozenset(ServerFamily) - {ServerFamily.TASKS}
        coordinator = _server(server_client, families)

        data = await coordinator._async_update_data()

        assert server_client.async_get_scheduled_tasks.await_count == 0
        assert data["scheduled_tasks"] == []
        assert data["running_tasks_count"] == 0
        assert data["library_scan_active"] is False

    async def test_all_families_preserves_existing_always_fetch_behaviour(
        self, server_client: MagicMock
    ) -> None:
        """Default (all families) still fetches every optional endpoint once per refresh."""
        coordinator = _server(server_client)

        await coordinator._async_update_data()

        assert _server_leaf_calls(server_client) == {
            "tasks": 1,
            "live_tv": 1,
            "activity": 1,
            "devices": 1,
            "plugins": 1,
        }

    async def test_two_consumers_of_one_family_share_one_fetch(
        self, server_client: MagicMock
    ) -> None:
        """Running-tasks and library-scan consumers are both served by one tasks fetch."""
        server_client.async_get_scheduled_tasks = AsyncMock(
            return_value=[{"State": "Running", "Key": "LibraryScan", "Name": "Scan"}]
        )
        coordinator = _server(server_client, frozenset({ServerFamily.TASKS}))

        data = await coordinator._async_update_data()

        assert server_client.async_get_scheduled_tasks.await_count == 1
        assert data["running_tasks_count"] == 1
        assert data["library_scan_active"] is True

    async def test_enabling_family_fetches_it_once_and_populates_it(
        self, server_client: MagicMock
    ) -> None:
        """A family absent before is fetched exactly once when it is later enabled."""
        server_client.async_get_plugins = AsyncMock(return_value=[{"Name": "Intro"}])

        before = _server(server_client, frozenset({ServerFamily.TASKS}))
        await before._async_update_data()
        assert server_client.async_get_plugins.await_count == 0

        after = _server(server_client, frozenset({ServerFamily.TASKS, ServerFamily.PLUGINS}))
        data = await after._async_update_data()

        assert server_client.async_get_plugins.await_count == 1
        assert data["plugins"] == [{"Name": "Intro"}]
        assert data["plugin_count"] == 1


class TestDiscoveryFamilyFetchGating:
    """Acceptance (1): discovery fetches only for families with enabled consumers."""

    async def test_only_next_up_fetches_no_other_category_or_count(
        self, discovery_client: MagicMock
    ) -> None:
        """With only next-up enabled, resumable, latest, suggestions and counts are not fetched."""
        coordinator = _discovery(discovery_client, frozenset({DiscoveryFamily.NEXT_UP}))

        await coordinator._async_update_data()

        assert _discovery_leaf_calls(discovery_client) == {
            "next_up": 1,
            "continue_watching": 0,
            "recently_added": 0,
            "suggestions": 0,
            "user_counts": 0,
        }

    async def test_enabling_user_counts_fetches_once_and_populates(
        self, discovery_client: MagicMock
    ) -> None:
        """Enabling one more family fetches it once and fills its data."""
        before = _discovery(discovery_client, frozenset({DiscoveryFamily.NEXT_UP}))
        await before._async_update_data()
        assert discovery_client.async_get_playlist_count.await_count == 0

        after = _discovery(
            discovery_client,
            frozenset({DiscoveryFamily.NEXT_UP, DiscoveryFamily.USER_COUNTS}),
        )
        data = await after._async_update_data()

        assert discovery_client.async_get_playlist_count.await_count == 1
        assert data["user_counts"]["favorites_count"] == 3
        assert data["user_counts"]["playlist_count"] == 6

    async def test_all_families_preserves_existing_fetch_behaviour(
        self, discovery_client: MagicMock
    ) -> None:
        """Default (all families) still fetches every discovery section once."""
        coordinator = _discovery(discovery_client)

        await coordinator._async_update_data()

        assert _discovery_leaf_calls(discovery_client) == {
            "next_up": 1,
            "continue_watching": 1,
            "recently_added": 1,
            "suggestions": 1,
            "user_counts": 1,
        }

    async def test_skipped_family_returns_empty_default(self, discovery_client: MagicMock) -> None:
        """A skipped section is returned as its empty default, not missing."""
        coordinator = _discovery(discovery_client, frozenset({DiscoveryFamily.NEXT_UP}))

        data = await coordinator._async_update_data()

        assert data["continue_watching"] == []
        assert data["recently_added"] == []
        assert data["suggestions"] == []
        assert data["user_counts"] == {
            "favorites_count": 0,
            "played_count": 0,
            "resumable_count": 0,
            "playlist_count": 0,
        }

    async def test_two_consumers_of_one_family_share_one_fetch(
        self, discovery_client: MagicMock
    ) -> None:
        """A cache-miss refresh issues one next-up fetch regardless of consumer count."""
        coordinator = _discovery(discovery_client, frozenset({DiscoveryFamily.NEXT_UP}))

        await coordinator._async_update_data()

        assert discovery_client.async_get_next_up.await_count == 1


class TestConsumerDerivation:
    """Derive requested families from enabled sensor and image consumers."""

    def test_no_registry_entries_means_every_family_is_enabled(self) -> None:
        """First install: entities are not registered yet, so every family stays on."""
        assert enabled_server_families(SERVER_ID, frozenset()) == ALL_SERVER_FAMILIES
        assert enabled_discovery_families(SERVER_ID, USER_ID, frozenset()) == ALL_DISCOVERY_FAMILIES

    def test_disabling_every_server_consumer_of_plugins_drops_the_family(self) -> None:
        """Disabling the plugin count sensor removes only the plugins family."""
        disabled = frozenset({f"{SERVER_ID}_plugins"})

        families = enabled_server_families(SERVER_ID, disabled)

        assert ServerFamily.PLUGINS not in families
        assert ServerFamily.DEVICES in families
        assert ServerFamily.ACTIVITY in families

    def test_tasks_family_stays_enabled_while_one_of_two_consumers_is_on(self) -> None:
        """Library-scan binary sensor disabled but running-tasks sensor enabled keeps tasks."""
        disabled = frozenset({f"{SERVER_ID}_library_scan_active"})

        assert ServerFamily.TASKS in enabled_server_families(SERVER_ID, disabled)

    def test_image_only_consumer_keeps_next_up_family(self) -> None:
        """Next-up image enabled with next-up sensor disabled still requires next-up data."""
        disabled = frozenset(
            {
                f"{SERVER_ID}_{USER_ID}_next_up",
            }
        )

        families = enabled_discovery_families(SERVER_ID, USER_ID, disabled)

        assert DiscoveryFamily.NEXT_UP in families

    def test_only_next_up_enabled_for_user_a_disables_other_families(self) -> None:
        """All consumers except next-up (sensor and image) disabled for user A."""
        disabled = frozenset(
            {
                f"{SERVER_ID}_{USER_ID}_continue_watching",
                f"{SERVER_ID}_{USER_ID}_continue_watching_image",
                f"{SERVER_ID}_{USER_ID}_recently_added",
                f"{SERVER_ID}_{USER_ID}_recently_added_image",
                f"{SERVER_ID}_{USER_ID}_suggestions",
                f"{SERVER_ID}_{USER_ID}_suggestions_image",
                f"{SERVER_ID}_{USER_ID}_favorites_count",
                f"{SERVER_ID}_{USER_ID}_played_count",
                f"{SERVER_ID}_{USER_ID}_in_progress_count",
                f"{SERVER_ID}_{USER_ID}_playlist_count",
            }
        )

        families = enabled_discovery_families(SERVER_ID, USER_ID, disabled)

        assert families == frozenset({DiscoveryFamily.NEXT_UP})

    def test_other_users_disabled_entities_do_not_affect_user(self) -> None:
        """Only this user's unique ids are considered."""
        disabled = frozenset({f"{SERVER_ID}_otherUser_next_up"})

        assert enabled_discovery_families(SERVER_ID, USER_ID, disabled) == ALL_DISCOVERY_FAMILIES

    def test_every_family_has_at_least_one_consumer(self) -> None:
        """No optional family exists without a consumer that could request it."""
        assert set(SERVER_CONSUMER_SUFFIXES.values()) == set(ServerFamily)
        assert set(DISCOVERY_CONSUMER_SUFFIXES.values()) == set(DiscoveryFamily)


class TestSetupWiresFamilies:
    """The setup path passes registry-derived families to the coordinators."""

    async def test_disabled_plugin_entity_removes_plugins_family_at_setup(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, str],
    ) -> None:
        """A user-disabled plugin sensor is registered as disabled and drops the family."""
        mock_config_entry.add_to_hass(hass)
        registry = er.async_get(hass)
        registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{mock_server_info['Id']}_plugins",
            config_entry=mock_config_entry,
            disabled_by=er.RegistryEntryDisabler.USER,
        )

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch("custom_components.embymedia.EmbyDataUpdateCoordinator") as session_cls,
            patch("custom_components.embymedia.EmbyServerCoordinator") as server_cls,
            patch("custom_components.embymedia.EmbyLibraryCoordinator") as library_cls,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)
            client.async_get_users = AsyncMock(return_value=[])
            session_cls.return_value = create_mock_session_coordinator()
            server_cls.return_value = create_mock_server_coordinator()
            library_cls.return_value = create_mock_library_coordinator()

            await hass.config_entries.async_setup(mock_config_entry.entry_id)

        families = server_cls.call_args.kwargs["families"]
        assert ServerFamily.PLUGINS not in families
        assert ServerFamily.TASKS in families


class TestDisableAfterSetupDropsFamily:
    """Disabling a consumer after setup reloads the entry so its family stops polling."""

    async def test_disabling_plugin_entity_after_setup_drops_plugins_family(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, str],
    ) -> None:
        """Disabling the plugin sensor after setup reloads the entry without the plugins family."""
        mock_config_entry.add_to_hass(hass)
        registry = er.async_get(hass)
        plugin_entity = registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{mock_server_info['Id']}_plugins",
            config_entry=mock_config_entry,
        )

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch("custom_components.embymedia.EmbyDataUpdateCoordinator") as session_cls,
            patch("custom_components.embymedia.EmbyServerCoordinator") as server_cls,
            patch("custom_components.embymedia.EmbyLibraryCoordinator") as library_cls,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)
            client.async_get_users = AsyncMock(return_value=[])
            session_cls.return_value = create_mock_session_coordinator()
            server_cls.return_value = create_mock_server_coordinator()
            library_cls.return_value = create_mock_library_coordinator()

            await hass.config_entries.async_setup(mock_config_entry.entry_id)
            assert ServerFamily.PLUGINS in server_cls.call_args.kwargs["families"]

            registry.async_update_entity(
                plugin_entity.entity_id, disabled_by=er.RegistryEntryDisabler.USER
            )
            await hass.async_block_till_done()

        assert server_cls.call_count == 2
        assert ServerFamily.PLUGINS not in server_cls.call_args.kwargs["families"]

    async def test_disabling_one_of_two_consumers_keeps_family_without_reload(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, str],
    ) -> None:
        """Disabling one of two tasks consumers leaves the family enabled, so no reload."""
        mock_config_entry.add_to_hass(hass)
        registry = er.async_get(hass)
        server_id = mock_server_info["Id"]
        registry.async_get_or_create(
            "sensor", DOMAIN, f"{server_id}_running_tasks", config_entry=mock_config_entry
        )
        scan_entity = registry.async_get_or_create(
            "binary_sensor",
            DOMAIN,
            f"{server_id}_library_scan_active",
            config_entry=mock_config_entry,
        )

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch("custom_components.embymedia.EmbyDataUpdateCoordinator") as session_cls,
            patch("custom_components.embymedia.EmbyServerCoordinator") as server_cls,
            patch("custom_components.embymedia.EmbyLibraryCoordinator") as library_cls,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)
            client.async_get_users = AsyncMock(return_value=[])
            session_cls.return_value = create_mock_session_coordinator()
            server_cls.return_value = create_mock_server_coordinator()
            library_cls.return_value = create_mock_library_coordinator()

            await hass.config_entries.async_setup(mock_config_entry.entry_id)

            registry.async_update_entity(
                scan_entity.entity_id, disabled_by=er.RegistryEntryDisabler.USER
            )
            await hass.async_block_till_done()

        assert server_cls.call_count == 1
        assert ServerFamily.TASKS in server_cls.call_args.kwargs["families"]

    async def test_registry_create_and_other_entry_events_do_not_reload(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, str],
    ) -> None:
        """Create events and disables of another entry's entity never reload this entry."""
        mock_config_entry.add_to_hass(hass)
        registry = er.async_get(hass)
        other_entry = MockConfigEntry(domain=DOMAIN, data={}, unique_id="other")
        other_entry.add_to_hass(hass)
        other_plugin = registry.async_get_or_create(
            "sensor", DOMAIN, "other_plugins", config_entry=other_entry
        )

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch("custom_components.embymedia.EmbyDataUpdateCoordinator") as session_cls,
            patch("custom_components.embymedia.EmbyServerCoordinator") as server_cls,
            patch("custom_components.embymedia.EmbyLibraryCoordinator") as library_cls,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)
            client.async_get_users = AsyncMock(return_value=[])
            session_cls.return_value = create_mock_session_coordinator()
            server_cls.return_value = create_mock_server_coordinator()
            library_cls.return_value = create_mock_library_coordinator()

            await hass.config_entries.async_setup(mock_config_entry.entry_id)

            # Remove event for this entry's entity: action is not "update".
            plugin_entity = registry.async_get_or_create(
                "sensor",
                DOMAIN,
                f"{mock_server_info['Id']}_plugins",
                config_entry=mock_config_entry,
            )
            registry.async_remove(plugin_entity.entity_id)
            # Disable of another entry's entity: config_entry_id does not match.
            registry.async_update_entity(
                other_plugin.entity_id, disabled_by=er.RegistryEntryDisabler.USER
            )
            await hass.async_block_till_done()

        assert server_cls.call_count == 1
