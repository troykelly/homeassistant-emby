"""Tests for Emby integration setup."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SSL, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import (
    CONF_API_KEY,
    CONF_ENABLE_WEBSOCKET,
    CONF_SCAN_INTERVAL,
    CONF_USER_ID,
    CONF_VERIFY_SSL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EmbyRuntimeData,
    EmbyServerInfo,
    NextUpItem,
    UserCountsResult,
)
from custom_components.embymedia.exceptions import (
    EmbyAuthenticationError,
    EmbyConnectionError,
    EmbyServerError,
)
from tests.ha_test_support import MockConfigEntry

from .conftest import (
    add_coordinator_mocks,
    create_mock_library_coordinator,
    create_mock_server_coordinator,
    create_mock_session_coordinator,
    get_entry_device,
)


class TestSetupEntry:
    """Test integration setup."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("configured_user", "cancel_on_unload"),
        [(True, False), (False, False), (False, True)],
        ids=["configured-user", "partial-failure", "unload"],
    )
    async def test_optional_discovery_refresh_lifecycle(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: EmbyServerInfo,
        configured_user: bool,
        cancel_on_unload: bool,
    ) -> None:
        """Load players before a slow count and update or cancel discovery work."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            data=mock_config_entry.data
            if not configured_user
            else {**mock_config_entry.data, CONF_USER_ID: "slow-user"},
            options={CONF_ENABLE_WEBSOCKET: False},
        )
        entry.add_to_hass(hass)
        forwarding_done = asyncio.Event()
        count_started = asyncio.Event()
        release_count = asyncio.Event()
        count_cancelled = asyncio.Event()
        count_finished = asyncio.Event()
        count_updated = asyncio.Event()
        two_counts_started = asyncio.Event()
        started_users: set[str] = set()
        cancelled_users: set[str] = set()
        requested_next_up: set[str] = set()
        initial_users = {"slow-user", "second-user"}
        discovery_started_after_forwarding: list[bool] = []
        forward = hass.config_entries.async_forward_entry_setups

        async def forward_platforms(config_entry: MockConfigEntry, platforms: list[str]) -> None:
            await forward(config_entry, platforms)
            forwarding_done.set()

        async def fetch_next_up(user_id: str) -> list[NextUpItem]:
            discovery_started_after_forwarding.append(forwarding_done.is_set())
            requested_next_up.add(user_id)
            if user_id == "failed-user":
                raise EmbyConnectionError("test discovery failure")
            return []

        async def fetch_count(user_id: str, filters: str) -> int:
            if filters != "IsResumable" or (user_id != "slow-user" and not cancel_on_unload):
                return 0
            discovery_started_after_forwarding.append(forwarding_done.is_set())
            started_users.add(user_id)
            if len(started_users) >= 2:
                two_counts_started.set()
            count_started.set()
            try:
                await release_count.wait()
            except asyncio.CancelledError:
                count_cancelled.set()
                cancelled_users.add(user_id)
                raise
            finally:
                count_finished.set()
            return 4

        async def fetch_all_counts(user_id: str) -> UserCountsResult:
            return await EmbyClient.async_get_all_user_counts(client, user_id)

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as client_class,
            patch.object(
                hass.config_entries, "async_forward_entry_setups", side_effect=forward_platforms
            ),
        ):
            client = client_class.return_value
            add_coordinator_mocks(client)
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)
            client.async_get_sessions = AsyncMock(
                return_value=[
                    {
                        "Id": "session-1",
                        "DeviceId": "client-1",
                        "DeviceName": "Living Room TV",
                        "Client": "Emby Theater",
                        "SupportsRemoteControl": True,
                    }
                ]
            )
            users = [{"Id": "slow-user", "Name": "Slow"}]
            if cancel_on_unload:
                users.extend(
                    [
                        {"Id": "second-user", "Name": "Second"},
                        {"Id": "queued-user", "Name": "Queued"},
                    ]
                )
            users.append({"Id": "failed-user", "Name": "Failed"})
            client.async_get_users = AsyncMock(return_value=users)
            client.async_get_playlist_count = AsyncMock(return_value=0)
            client.async_get_next_up = AsyncMock(side_effect=fetch_next_up)
            client.async_get_user_item_count = AsyncMock(side_effect=fetch_count)
            client.async_get_all_user_counts = AsyncMock(side_effect=fetch_all_counts)

            try:
                assert await asyncio.wait_for(hass.config_entries.async_setup(entry.entry_id), 10)
                await asyncio.wait_for(count_started.wait(), 5)
                assert entry.state is ConfigEntryState.LOADED
                assert not count_finished.is_set()
                assert discovery_started_after_forwarding and all(
                    discovery_started_after_forwarding
                )

                registry = er.async_get(hass)
                server_id = mock_server_info["Id"]
                player_id = registry.async_get_entity_id(
                    "media_player", DOMAIN, f"{server_id}_client-1"
                )
                count_id = registry.async_get_entity_id(
                    "sensor", DOMAIN, f"{server_id}_slow-user_in_progress_count"
                )
                assert player_id is not None and hass.states.get(player_id) is not None
                assert count_id is not None
                state = hass.states.get(count_id)
                assert state is not None and state.state == STATE_UNAVAILABLE

                coordinators = entry.runtime_data.discovery_coordinators
                assert coordinators is not None
                if cancel_on_unload:
                    assert len(coordinators) == 4
                    await asyncio.wait_for(two_counts_started.wait(), 5)
                    assert started_users == requested_next_up == initial_users
                    assert not count_finished.is_set()
                    assert await hass.config_entries.async_unload(entry.entry_id)
                    assert count_cancelled.is_set() and count_finished.is_set()
                    assert started_users == requested_next_up == cancelled_users == initial_users
                    assert coordinators["slow-user"].data is None
                else:
                    await asyncio.wait_for(hass.async_block_till_done(), 5)
                    assert not count_finished.is_set()

                    @callback
                    def on_state_change(_event: object) -> None:
                        count_updated.set()

                    unsubscribe = async_track_state_change_event(hass, [count_id], on_state_change)
                    try:
                        release_count.set()
                        await asyncio.wait_for(count_updated.wait(), 5)
                    finally:
                        unsubscribe()
                    state = hass.states.get(count_id)
                    assert state is not None and state.state == "4"
                    assert count_finished.is_set() and not count_cancelled.is_set()
                    if not configured_user:
                        assert not coordinators["failed-user"].last_update_success
                        assert coordinators["failed-user"].data is None
                    assert await hass.config_entries.async_unload(entry.entry_id)
            finally:
                release_count.set()

    @pytest.mark.asyncio
    async def test_setup_entry_success(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test entry sets up correctly with all coordinators."""
        mock_config_entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)
            client.async_get_sessions = AsyncMock(return_value=[])

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            result = await hass.config_entries.async_setup(mock_config_entry.entry_id)

            assert result is True
            assert mock_config_entry.state is ConfigEntryState.LOADED
            # Verify session coordinator was created with correct params
            mock_session_coordinator_class.assert_called_once()
            call_kwargs = mock_session_coordinator_class.call_args.kwargs
            assert call_kwargs["hass"] is hass
            assert call_kwargs["server_id"] == mock_server_info["Id"]
            assert call_kwargs["server_name"] == mock_server_info["ServerName"]
            # Verify runtime_data is EmbyRuntimeData with all coordinators
            assert isinstance(mock_config_entry.runtime_data, EmbyRuntimeData)
            assert mock_config_entry.runtime_data.session_coordinator is session_coordinator
            assert mock_config_entry.runtime_data.server_coordinator is server_coordinator
            assert mock_config_entry.runtime_data.library_coordinator is library_coordinator

    @pytest.mark.asyncio
    async def test_setup_entry_coordinator_first_refresh(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test all coordinator first refreshes are called during setup."""
        mock_config_entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            await hass.config_entries.async_setup(mock_config_entry.entry_id)

            # All coordinators should have first refresh called
            session_coordinator.async_config_entry_first_refresh.assert_called_once()
            server_coordinator.async_config_entry_first_refresh.assert_called_once()
            library_coordinator.async_config_entry_first_refresh.assert_called_once()

    @pytest.mark.asyncio
    async def test_setup_entry_scan_interval_from_options(
        self,
        hass: HomeAssistant,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test scan interval is taken from options."""
        custom_scan_interval = 60
        entry = MockConfigEntry(
            domain=DOMAIN,
            title="Test Server",
            data={
                CONF_HOST: "emby.local",
                CONF_PORT: 8096,
                CONF_SSL: False,
                CONF_API_KEY: "test-api-key",
                CONF_VERIFY_SSL: True,
            },
            options={CONF_SCAN_INTERVAL: custom_scan_interval},
            unique_id="test-server-id",
        )
        entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            await hass.config_entries.async_setup(entry.entry_id)

            call_kwargs = mock_session_coordinator_class.call_args.kwargs
            assert call_kwargs["scan_interval"] == custom_scan_interval

    @pytest.mark.asyncio
    async def test_setup_entry_default_scan_interval(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test default scan interval when not in options."""
        mock_config_entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            await hass.config_entries.async_setup(mock_config_entry.entry_id)

            call_kwargs = mock_session_coordinator_class.call_args.kwargs
            assert call_kwargs["scan_interval"] == DEFAULT_SCAN_INTERVAL

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [
            EmbyConnectionError("Connection refused"),
            EmbyServerError("Invalid Emby server information"),
        ],
    )
    async def test_setup_entry_connection_failure(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        error: Exception,
    ) -> None:
        """Test setup raises ConfigEntryNotReady on connection failure."""
        mock_config_entry.add_to_hass(hass)

        with patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class:
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(side_effect=error)

            result = await hass.config_entries.async_setup(mock_config_entry.entry_id)

            assert result is False
            assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    @pytest.mark.asyncio
    async def test_setup_entry_auth_failure(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test setup raises ConfigEntryAuthFailed on auth failure."""
        mock_config_entry.add_to_hass(hass)

        with patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class:
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(
                side_effect=EmbyAuthenticationError("Invalid API key")
            )

            result = await hass.config_entries.async_setup(mock_config_entry.entry_id)

            assert result is False
            assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


class TestUnloadEntry:
    """Test integration unload."""

    @pytest.mark.asyncio
    async def test_unload_entry(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test entry unloads cleanly."""
        mock_config_entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            await hass.config_entries.async_setup(mock_config_entry.entry_id)
            assert mock_config_entry.state is ConfigEntryState.LOADED

            result = await hass.config_entries.async_unload(mock_config_entry.entry_id)

            assert result is True
            assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
            client.close.assert_awaited_once()


class TestOptionsUpdate:
    """Test options update handling."""

    @pytest.mark.asyncio
    async def test_options_update_reloads_entry(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test options update triggers reload."""
        mock_config_entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            await hass.config_entries.async_setup(mock_config_entry.entry_id)
            assert mock_config_entry.state is ConfigEntryState.LOADED

            # Update options - this should trigger reload
            hass.config_entries.async_update_entry(mock_config_entry, options={"scan_interval": 30})
            await hass.async_block_till_done()

            # Entry should be reloaded (still LOADED)
            assert mock_config_entry.state is ConfigEntryState.LOADED


class TestMultipleEntries:
    """Test multiple config entries."""

    @pytest.mark.asyncio
    async def test_multiple_entries(
        self,
        hass: HomeAssistant,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test multiple config entries supported."""
        server_info_1 = {**mock_server_info, "Id": "server-1", "ServerName": "Server 1"}
        server_info_2 = {**mock_server_info, "Id": "server-2", "ServerName": "Server 2"}

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
        ):
            # Mock to return different info based on host
            def create_client(*args: object, **kwargs: object) -> MagicMock:
                client = MagicMock()
                client.async_validate_connection = AsyncMock(return_value=True)
                client.async_get_users = AsyncMock(return_value=[])  # No users for discovery
                host = kwargs.get("host", "")
                if host == "server1.local":
                    client.async_get_server_info = AsyncMock(return_value=server_info_1)
                else:
                    client.async_get_server_info = AsyncMock(return_value=server_info_2)
                return client

            mock_client_class.side_effect = create_client

            # Create coordinators for each call
            def create_session_coord(*args: object, **kwargs: object) -> MagicMock:
                return create_mock_session_coordinator(
                    server_id=str(kwargs.get("server_id", "test")),
                    server_name=str(kwargs.get("server_name", "Test")),
                )

            def create_server_coord(*args: object, **kwargs: object) -> MagicMock:
                return create_mock_server_coordinator(
                    server_id=str(kwargs.get("server_id", "test")),
                    server_name=str(kwargs.get("server_name", "Test")),
                )

            def create_library_coord(*args: object, **kwargs: object) -> MagicMock:
                return create_mock_library_coordinator(
                    server_id=str(kwargs.get("server_id", "test")),
                )

            mock_session_coordinator_class.side_effect = create_session_coord
            mock_server_coordinator_class.side_effect = create_server_coord
            mock_library_coordinator_class.side_effect = create_library_coord

            # Create and add entries one at a time to ensure they setup properly
            entry1 = MockConfigEntry(
                domain=DOMAIN,
                title="Server 1",
                data={
                    CONF_HOST: "server1.local",
                    CONF_PORT: 8096,
                    CONF_SSL: False,
                    CONF_API_KEY: "key1",
                    CONF_VERIFY_SSL: True,
                },
                unique_id="server-1",
            )
            entry1.add_to_hass(hass)
            result1 = await hass.config_entries.async_setup(entry1.entry_id)

            entry2 = MockConfigEntry(
                domain=DOMAIN,
                title="Server 2",
                data={
                    CONF_HOST: "server2.local",
                    CONF_PORT: 8096,
                    CONF_SSL: False,
                    CONF_API_KEY: "key2",
                    CONF_VERIFY_SSL: True,
                },
                unique_id="server-2",
            )
            entry2.add_to_hass(hass)
            result2 = await hass.config_entries.async_setup(entry2.entry_id)

            assert result1 is True
            assert result2 is True
            assert entry1.state is ConfigEntryState.LOADED
            assert entry2.state is ConfigEntryState.LOADED
            # Both entries have EmbyRuntimeData with coordinators
            assert isinstance(entry1.runtime_data, EmbyRuntimeData)
            assert isinstance(entry2.runtime_data, EmbyRuntimeData)
            assert entry1.runtime_data.session_coordinator is not None
            assert entry2.runtime_data.session_coordinator is not None


class TestServerDeviceRegistration:
    """Test server device registration."""

    @pytest.mark.asyncio
    async def test_server_device_registered_before_entities(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test that the Emby server device is registered before entity setup.

        This fixes the via_device warning where entities reference
        a server device that doesn't exist yet.
        """
        mock_config_entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            await hass.config_entries.async_setup(mock_config_entry.entry_id)

            # Verify server device was registered
            server_device = get_entry_device(
                hass, mock_config_entry.entry_id, (DOMAIN, mock_server_info["Id"])
            )

            assert server_device.identifiers == {(DOMAIN, mock_server_info["Id"])}
            assert server_device.manufacturer == "Emby"
            assert server_device.model == "Emby Server"
            assert server_device.name == mock_server_info["ServerName"]
            assert server_device.sw_version == mock_server_info["Version"]

    @pytest.mark.asyncio
    async def test_server_device_has_config_entry(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test server device is linked to config entry."""
        mock_config_entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            await hass.config_entries.async_setup(mock_config_entry.entry_id)

            # Issue #522: DeviceEntry.config_entries is deprecated in HA 2026.10. Ask the
            # registry which devices the entry owns; this works on every supported HA.
            owned = dr.async_entries_for_config_entry(
                dr.async_get(hass), mock_config_entry.entry_id
            )
            assert [device.identifiers for device in owned] == [{(DOMAIN, mock_server_info["Id"])}]


class TestWebSocketSetup:
    """Test WebSocket setup during integration initialization."""

    @pytest.mark.asyncio
    async def test_setup_starts_websocket(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test WebSocket is started during setup."""
        mock_config_entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            await hass.config_entries.async_setup(mock_config_entry.entry_id)

            # WebSocket setup should be called on session coordinator
            session_coordinator.async_setup_websocket.assert_called_once()

    @pytest.mark.asyncio
    async def test_unload_stops_websocket(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test WebSocket is stopped during unload."""
        mock_config_entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            await hass.config_entries.async_setup(mock_config_entry.entry_id)
            assert mock_config_entry.state is ConfigEntryState.LOADED

            await hass.config_entries.async_unload(mock_config_entry.entry_id)

            # WebSocket shutdown should be called via on_unload callback
            session_coordinator.async_shutdown_websocket.assert_called_once()

    @pytest.mark.asyncio
    async def test_setup_succeeds_if_websocket_fails(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test integration setup succeeds even if WebSocket setup fails."""
        mock_config_entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        # Make WebSocket setup fail with a specific exception type
        from custom_components.embymedia.exceptions import EmbyWebSocketError

        session_coordinator.async_setup_websocket = AsyncMock(
            side_effect=EmbyWebSocketError("WebSocket failed")
        )
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            # Setup should still succeed
            result = await hass.config_entries.async_setup(mock_config_entry.entry_id)

            assert result is True
            assert mock_config_entry.state is ConfigEntryState.LOADED


class TestBackwardCompatibility:
    """Test backward compatibility with old runtime_data access."""

    @pytest.mark.asyncio
    async def test_coordinator_property_returns_session_coordinator(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test that runtime_data.coordinator returns session_coordinator for backward compatibility."""
        mock_config_entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            await hass.config_entries.async_setup(mock_config_entry.entry_id)

            # The .coordinator property should return session_coordinator
            assert mock_config_entry.runtime_data.coordinator is session_coordinator


class TestRuntimeDataDiscoveryCoordinator:
    """Test EmbyRuntimeData discovery_coordinator property."""

    def test_discovery_coordinator_returns_first_when_exists(self) -> None:
        """Test discovery_coordinator returns first coordinator from dict."""
        from custom_components.embymedia.coordinator_discovery import EmbyDiscoveryCoordinator

        mock_coordinator = MagicMock(spec=EmbyDiscoveryCoordinator)
        runtime_data = EmbyRuntimeData(
            session_coordinator=MagicMock(),
            server_coordinator=MagicMock(),
            library_coordinator=MagicMock(),
            discovery_coordinators={"user1": mock_coordinator},
        )

        assert runtime_data.discovery_coordinator is mock_coordinator

    def test_discovery_coordinator_returns_none_when_empty(self) -> None:
        """Test discovery_coordinator returns None when dict is empty."""
        runtime_data = EmbyRuntimeData(
            session_coordinator=MagicMock(),
            server_coordinator=MagicMock(),
            library_coordinator=MagicMock(),
            discovery_coordinators={},
        )

        assert runtime_data.discovery_coordinator is None


class TestAdminContextDiscoverySetup:
    """Test discovery coordinator setup for admin context."""

    @pytest.mark.asyncio
    async def test_admin_context_creates_coordinators_for_all_users(
        self,
        hass: HomeAssistant,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test admin context creates discovery coordinators for all users."""
        # Config entry without user_id (admin context)
        config_entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_HOST: "emby.local",
                CONF_PORT: 8096,
                CONF_SSL: False,
                CONF_API_KEY: "test-api-key",
                CONF_VERIFY_SSL: False,
            },
            options={
                CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
                "enable_discovery_sensors": True,
            },
        )
        config_entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        mock_users = [
            {"Id": "user1", "Name": "User One"},
            {"Id": "user2", "Name": "User Two"},
            {"Id": "", "Name": "Invalid User"},  # Empty ID should be skipped
        ]

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyDiscoveryCoordinator",
            ) as mock_discovery_coordinator_class,
        ):
            discovery = mock_discovery_coordinator_class.return_value
            discovery.server_id = mock_server_info["Id"]
            discovery.user_id = "user1"
            discovery.user_name = "User One"
            discovery.data = {}
            discovery.async_refresh = AsyncMock()
            discovery.add_listener = MagicMock(return_value=lambda: None)
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)
            client.async_get_users = AsyncMock(return_value=mock_users)

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            await hass.config_entries.async_setup(config_entry.entry_id)

            # Should create coordinators for user1 and user2, but not empty ID
            assert mock_discovery_coordinator_class.call_count == 2

    @pytest.mark.asyncio
    async def test_discovery_coordinators_use_configurable_scan_interval(
        self,
        hass: HomeAssistant,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test discovery coordinators use configured scan interval from options."""
        from custom_components.embymedia.const import (
            CONF_DISCOVERY_SCAN_INTERVAL,
            CONF_USER_ID,
        )

        # Config entry with custom discovery scan interval
        config_entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_HOST: "emby.local",
                CONF_PORT: 8096,
                CONF_SSL: False,
                CONF_API_KEY: "test-api-key",
                CONF_VERIFY_SSL: False,
                CONF_USER_ID: "test-user-123",
            },
            options={
                CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
                "enable_discovery_sensors": True,
                CONF_DISCOVERY_SCAN_INTERVAL: 1800,  # 30 minutes
            },
        )
        config_entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyDiscoveryCoordinator",
            ) as mock_discovery_coordinator_class,
        ):
            discovery = mock_discovery_coordinator_class.return_value
            discovery.server_id = mock_server_info["Id"]
            discovery.user_id = "test-user-123"
            discovery.user_name = "Test User"
            discovery.data = {}
            discovery.async_refresh = AsyncMock()
            discovery.add_listener = MagicMock(return_value=lambda: None)
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            await hass.config_entries.async_setup(config_entry.entry_id)

            # Verify discovery coordinator was created with custom scan interval
            assert mock_discovery_coordinator_class.call_count == 1
            call_kwargs = mock_discovery_coordinator_class.call_args[1]
            assert call_kwargs["scan_interval"] == 1800


class TestDiscoveryUserFetchError:
    """Test handling of user fetch errors for discovery sensors."""

    @pytest.mark.asyncio
    async def test_setup_handles_user_fetch_error_gracefully(
        self,
        hass: HomeAssistant,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Test setup continues even if fetching users for discovery fails."""
        from custom_components.embymedia.exceptions import EmbyError

        config_entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_HOST: "emby.local",
                CONF_PORT: 8096,
                CONF_SSL: False,
                CONF_API_KEY: "test-api-key",
                CONF_VERIFY_SSL: True,
            },
            options={
                CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
            },
            unique_id="test-server-id",
        )
        config_entry.add_to_hass(hass)

        session_coordinator = create_mock_session_coordinator()
        server_coordinator = create_mock_server_coordinator()
        library_coordinator = create_mock_library_coordinator()

        with (
            patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class,
            patch(
                "custom_components.embymedia.EmbyDataUpdateCoordinator",
            ) as mock_session_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyServerCoordinator",
            ) as mock_server_coordinator_class,
            patch(
                "custom_components.embymedia.EmbyLibraryCoordinator",
            ) as mock_library_coordinator_class,
        ):
            client = mock_client_class.return_value
            client.async_validate_connection = AsyncMock(return_value=True)
            client.async_get_server_info = AsyncMock(return_value=mock_server_info)
            # User fetch fails with EmbyError
            client.async_get_users = AsyncMock(side_effect=EmbyError("Failed to get users"))

            mock_session_coordinator_class.return_value = session_coordinator
            mock_server_coordinator_class.return_value = server_coordinator
            mock_library_coordinator_class.return_value = library_coordinator

            # Setup should still succeed even though user fetch failed
            result = await hass.config_entries.async_setup(config_entry.entry_id)

            # Entry should be loaded successfully
            assert result is True
            assert config_entry.state is ConfigEntryState.LOADED

            # Runtime data should exist but discovery_coordinators should be empty
            assert isinstance(config_entry.runtime_data, EmbyRuntimeData)
            assert config_entry.runtime_data.discovery_coordinators == {}
