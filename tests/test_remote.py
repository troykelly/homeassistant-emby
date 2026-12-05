"""Tests for Emby remote platform."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.remote import RemoteEntityFeature
from homeassistant.core import HomeAssistant

from custom_components.embymedia.models import EmbySession

if TYPE_CHECKING:
    from custom_components.embymedia.remote import EmbyRemoteEntity


class TestEmbyRemoteEntity:
    """Test EmbyRemoteEntity class directly."""

    def test_remote_entity_unique_id(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test remote entity unique_id format."""
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {"device-1": MagicMock()}
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=MagicMock())

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        assert entity.unique_id == "server-123_device-1_remote"

    def test_remote_entity_name_is_none(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test remote entity name is None (uses device name only).

        Phase 11: Removed redundant 'Remote' suffix.
        Entity ID becomes remote.{device_name} instead of remote.{device_name}_remote.
        """
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {"device-1": MagicMock()}
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=MagicMock())

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        # _attr_name = None means entity uses device name only (no suffix)
        assert entity.name is None

    def test_remote_entity_is_on_when_session_exists(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test remote entity is_on returns True when session exists."""
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_session = EmbySession(
            session_id="session-1",
            device_id="device-1",
            device_name="Living Room TV",
            client_name="Emby Theater",
            supports_remote_control=True,
        )

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {"device-1": mock_session}
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=mock_session)

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        assert entity.is_on is True

    def test_remote_entity_is_on_when_session_missing(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test remote entity is_on returns False when session is missing."""
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {}
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=None)

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        assert entity.is_on is False

    def test_remote_entity_available_when_session_exists(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test remote entity is available when session exists."""
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_session = MagicMock()
        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {"device-1": mock_session}
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=mock_session)

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        assert entity.available is True

    def test_remote_entity_unavailable_when_session_missing(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test remote entity is unavailable when session is missing."""
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {}
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=None)

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        assert entity.available is False

    def test_remote_entity_supported_features(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test remote entity has no special features (basic command sending)."""
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {"device-1": MagicMock()}
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=MagicMock())

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        # No special features - just basic command sending
        assert entity.supported_features == RemoteEntityFeature(0)


class TestRemoteSendCommand:
    """Test sending remote commands."""

    @pytest.mark.asyncio
    async def test_send_command_single(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test send_command sends single command to Emby API."""
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_session = EmbySession(
            session_id="session-1",
            device_id="device-1",
            device_name="Living Room TV",
            client_name="Emby Theater",
            supports_remote_control=True,
        )

        mock_client = MagicMock()
        mock_client.async_send_command = AsyncMock()

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {"device-1": mock_session}
        mock_coordinator.client = mock_client
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=mock_session)

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        await entity.async_send_command(["GoHome"])

        mock_client.async_send_command.assert_called_once_with(
            session_id="session-1",
            command="GoHome",
            args=None,
        )

    @pytest.mark.asyncio
    async def test_send_command_multiple(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test send_command sends multiple commands sequentially."""
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_session = EmbySession(
            session_id="session-1",
            device_id="device-1",
            device_name="Living Room TV",
            client_name="Emby Theater",
            supports_remote_control=True,
        )

        mock_client = MagicMock()
        mock_client.async_send_command = AsyncMock()

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {"device-1": mock_session}
        mock_coordinator.client = mock_client
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=mock_session)

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        await entity.async_send_command(["MoveDown", "MoveDown", "Select"])

        assert mock_client.async_send_command.call_count == 3

    @pytest.mark.asyncio
    async def test_send_command_with_num_repeats(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test send_command respects num_repeats parameter."""
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_session = EmbySession(
            session_id="session-1",
            device_id="device-1",
            device_name="Living Room TV",
            client_name="Emby Theater",
            supports_remote_control=True,
        )

        mock_client = MagicMock()
        mock_client.async_send_command = AsyncMock()

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {"device-1": mock_session}
        mock_coordinator.client = mock_client
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=mock_session)

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        await entity.async_send_command(["VolumeUp"], num_repeats=3)

        # Should be called 3 times
        assert mock_client.async_send_command.call_count == 3

    @pytest.mark.asyncio
    async def test_send_command_session_not_found(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test send_command handles missing session gracefully."""
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_client = MagicMock()
        mock_client.async_send_command = AsyncMock()

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {}
        mock_coordinator.client = mock_client
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=None)

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        # Should not raise but also not call API
        await entity.async_send_command(["GoHome"])

        mock_client.async_send_command.assert_not_called()

    @pytest.mark.asyncio
    async def test_send_command_handles_api_error(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test send_command handles API errors gracefully."""
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_session = EmbySession(
            session_id="session-1",
            device_id="device-1",
            device_name="Living Room TV",
            client_name="Emby Theater",
            supports_remote_control=True,
        )

        from custom_components.embymedia.exceptions import EmbyError

        mock_client = MagicMock()
        mock_client.async_send_command = AsyncMock(side_effect=EmbyError("API Error"))

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {"device-1": mock_session}
        mock_coordinator.client = mock_client
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=mock_session)

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        # Issue #346: failure is surfaced to the caller as HomeAssistantError
        from homeassistant.exceptions import HomeAssistantError

        with pytest.raises(HomeAssistantError):
            await entity.async_send_command(["GoHome"])

        mock_client.async_send_command.assert_called_once()

    @pytest.mark.asyncio
    async def test_send_command_with_delay(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test send_command respects delay_secs parameter."""
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_session = EmbySession(
            session_id="session-1",
            device_id="device-1",
            device_name="Living Room TV",
            client_name="Emby Theater",
            supports_remote_control=True,
        )

        mock_client = MagicMock()
        mock_client.async_send_command = AsyncMock()

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {"device-1": mock_session}
        mock_coordinator.client = mock_client
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=mock_session)

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        # delay_secs is supported but we don't need to actually wait in tests
        await entity.async_send_command(["MoveDown", "Select"], delay_secs=0.1)

        assert mock_client.async_send_command.call_count == 2


class TestRemoteTurnOnOff:
    """Test remote turn on/off functionality."""

    @pytest.mark.asyncio
    async def test_turn_on_does_nothing(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test turn_on is a no-op (Emby clients don't have power control)."""
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_session = EmbySession(
            session_id="session-1",
            device_id="device-1",
            device_name="Living Room TV",
            client_name="Emby Theater",
            supports_remote_control=True,
        )

        mock_client = MagicMock()
        mock_client.async_send_command = AsyncMock()

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {"device-1": mock_session}
        mock_coordinator.client = mock_client
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=mock_session)

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        # Should not raise - just a no-op
        await entity.async_turn_on()

        # No commands sent
        mock_client.async_send_command.assert_not_called()

    @pytest.mark.asyncio
    async def test_turn_off_does_nothing(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test turn_off is a no-op (Emby clients don't have power control)."""
        from custom_components.embymedia.remote import EmbyRemoteEntity

        mock_session = EmbySession(
            session_id="session-1",
            device_id="device-1",
            device_name="Living Room TV",
            client_name="Emby Theater",
            supports_remote_control=True,
        )

        mock_client = MagicMock()
        mock_client.async_send_command = AsyncMock()

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {"device-1": mock_session}
        mock_coordinator.client = mock_client
        mock_coordinator.last_update_success = True
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
        mock_coordinator.get_session = MagicMock(return_value=mock_session)

        entity = EmbyRemoteEntity(mock_coordinator, "device-1")

        # Should not raise - just a no-op
        await entity.async_turn_off()

        # No commands sent
        mock_client.async_send_command.assert_not_called()


class TestAsyncSetupEntry:
    """Test async_setup_entry function."""

    @pytest.mark.asyncio
    async def test_setup_entry_adds_entities_for_sessions(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test setup_entry adds entities for existing sessions."""
        from custom_components.embymedia.remote import async_setup_entry

        mock_session = EmbySession(
            session_id="session-1",
            device_id="device-1",
            device_name="Living Room TV",
            client_name="Emby Theater",
            supports_remote_control=True,
        )

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {"device-1": mock_session}
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())

        mock_entry = MagicMock()
        mock_entry.runtime_data = MagicMock(session_coordinator=mock_coordinator)
        mock_entry.async_on_unload = MagicMock()

        added_entities: list = []

        def capture_entities(entities: list) -> None:
            added_entities.extend(entities)

        await async_setup_entry(hass, mock_entry, capture_entities)

        assert len(added_entities) == 1
        assert added_entities[0].unique_id == "server-123_device-1_remote"

    @pytest.mark.asyncio
    async def test_setup_entry_no_entities_when_no_sessions(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test setup_entry adds no entities when no sessions."""
        from custom_components.embymedia.remote import async_setup_entry

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {}
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())

        mock_entry = MagicMock()
        mock_entry.runtime_data = MagicMock(session_coordinator=mock_coordinator)
        mock_entry.async_on_unload = MagicMock()

        added_entities: list = []

        def capture_entities(entities: list) -> None:
            added_entities.extend(entities)

        await async_setup_entry(hass, mock_entry, capture_entities)

        assert len(added_entities) == 0

    @pytest.mark.asyncio
    async def test_setup_entry_no_entities_when_data_none(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test setup_entry adds no entities when data is None."""
        from custom_components.embymedia.remote import async_setup_entry

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = None  # Data is None
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())

        mock_entry = MagicMock()
        mock_entry.runtime_data = MagicMock(session_coordinator=mock_coordinator)
        mock_entry.async_on_unload = MagicMock()

        added_entities: list = []

        def capture_entities(entities: list) -> None:
            added_entities.extend(entities)

        await async_setup_entry(hass, mock_entry, capture_entities)

        assert len(added_entities) == 0

    @pytest.mark.asyncio
    async def test_setup_entry_registers_listener(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test setup_entry registers coordinator listener."""
        from custom_components.embymedia.remote import async_setup_entry

        mock_coordinator = MagicMock()
        mock_coordinator.server_id = "server-123"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.data = {}
        mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())

        mock_entry = MagicMock()
        mock_entry.runtime_data = MagicMock(session_coordinator=mock_coordinator)
        mock_entry.async_on_unload = MagicMock()

        await async_setup_entry(hass, mock_entry, MagicMock())

        mock_coordinator.async_add_listener.assert_called_once()
        mock_entry.async_on_unload.assert_called_once()


def _make_remote_entity_for_346(
    send_side_effect: list[object] | None = None,
) -> tuple[MagicMock, EmbyRemoteEntity]:
    """Build a remote entity whose client send_command follows a side-effect list."""
    from custom_components.embymedia.remote import EmbyRemoteEntity

    mock_session = EmbySession(
        session_id="session-1",
        device_id="device-1",
        device_name="Living Room TV",
        client_name="Emby Theater",
        supports_remote_control=True,
    )

    mock_client = MagicMock()
    mock_client.async_send_command = AsyncMock(side_effect=send_side_effect)

    mock_coordinator = MagicMock()
    mock_coordinator.server_id = "server-123"
    mock_coordinator.server_name = "Test Server"
    mock_coordinator.data = {"device-1": mock_session}
    mock_coordinator.client = mock_client
    mock_coordinator.last_update_success = True
    mock_coordinator.async_add_listener = MagicMock(return_value=MagicMock())
    mock_coordinator.get_session = MagicMock(return_value=mock_session)

    return mock_client, EmbyRemoteEntity(mock_coordinator, "device-1")


class TestRemoteSequenceFailure346:
    """Issue #346: a failed command must stop the sequence and surface to the caller."""

    @pytest.mark.asyncio
    async def test_first_command_failure_stops_sequence_and_raises(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Command one fails: command two is never sent and HomeAssistantError is raised."""
        from homeassistant.exceptions import HomeAssistantError

        from custom_components.embymedia.exceptions import EmbyError

        mock_client, entity = _make_remote_entity_for_346(
            send_side_effect=[EmbyError("MoveDown rejected"), None],
        )

        with pytest.raises(HomeAssistantError):
            await entity.async_send_command(["MoveDown", "Select"])

        # Command two (Select) must never be sent after command one failed.
        mock_client.async_send_command.assert_called_once()
        assert mock_client.async_send_command.call_args.kwargs["command"] == "MoveDown"

    @pytest.mark.asyncio
    async def test_failure_mid_repeat_stops_remaining_repeats(
        self,
        hass: HomeAssistant,
    ) -> None:
        """A failure on the second repeat stops further repeats (no more sends)."""
        from homeassistant.exceptions import HomeAssistantError

        from custom_components.embymedia.exceptions import EmbyError

        mock_client, entity = _make_remote_entity_for_346(
            send_side_effect=[None, EmbyError("boom"), None, None],
        )

        with pytest.raises(HomeAssistantError):
            await entity.async_send_command(["VolumeUp"], num_repeats=4)

        assert mock_client.async_send_command.call_count == 2

    @pytest.mark.asyncio
    async def test_os_error_is_translated_and_stops_sequence(
        self,
        hass: HomeAssistant,
    ) -> None:
        """A transport OSError is also translated to HomeAssistantError and stops the sequence."""
        from homeassistant.exceptions import HomeAssistantError

        mock_client, entity = _make_remote_entity_for_346(
            send_side_effect=[OSError("network down"), None],
        )

        with pytest.raises(HomeAssistantError, match="Living Room TV"):
            await entity.async_send_command(["GoHome", "Select"])

        mock_client.async_send_command.assert_called_once()

    @pytest.mark.asyncio
    async def test_failure_message_names_device_and_omits_upstream_text(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Translated message names the device and does not leak upstream URL/credentials."""
        from homeassistant.exceptions import HomeAssistantError

        from custom_components.embymedia.exceptions import EmbyError

        _, entity = _make_remote_entity_for_346(
            send_side_effect=[EmbyError("https://user:[PASSWORD]@emby.local/Sessions")],
        )

        with pytest.raises(HomeAssistantError) as excinfo:
            await entity.async_send_command(["GoHome"])

        message = str(excinfo.value)
        assert "Living Room TV" in message
        assert "SECRETKEY" not in message
        assert "emby.local" not in message
        assert "http" not in message

    @pytest.mark.asyncio
    async def test_successful_sequence_still_sends_all_commands(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Successful sequences are unchanged: every command is sent and nothing raises."""
        mock_client, entity = _make_remote_entity_for_346(send_side_effect=[None, None, None])

        await entity.async_send_command(["MoveDown", "MoveDown", "Select"])

        assert mock_client.async_send_command.call_count == 3

    @pytest.mark.asyncio
    async def test_failure_message_reports_progress_of_sequence(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Message reports how many commands were sent before the failure."""
        from homeassistant.exceptions import HomeAssistantError

        from custom_components.embymedia.exceptions import EmbyError

        _, entity = _make_remote_entity_for_346(
            send_side_effect=[None, None, EmbyError("boom"), None],
        )

        with pytest.raises(HomeAssistantError, match="after 2 of 4 commands"):
            await entity.async_send_command(["MoveDown", "MoveDown", "Select", "Back"])
