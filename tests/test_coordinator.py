"""Tests for Emby data update coordinator."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import timedelta
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.embymedia.const import (
    CONF_API_KEY,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from custom_components.embymedia.exceptions import (
    EmbyAuthenticationError,
    EmbyConnectionError,
)
from custom_components.embymedia.metrics import MetricsCollector
from tests.ha_test_support import MockConfigEntry

if TYPE_CHECKING:
    from custom_components.embymedia.const import EmbyConfigEntry


@pytest.fixture
def mock_emby_client() -> MagicMock:
    """Create a mock Emby API client."""
    client = MagicMock()
    client.async_get_sessions = AsyncMock(return_value=[])
    return client


@pytest.fixture
def mock_config_entry(hass: HomeAssistant) -> EmbyConfigEntry:
    """Create a mock config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "host": "emby.local",
            "port": 8096,
            CONF_API_KEY: "test-api-key",
        },
        options={},
        unique_id="server-123",
    )
    entry.add_to_hass(hass)
    return entry  # type: ignore[return-value]


@pytest.fixture
def mock_session_data() -> list[dict]:
    """Create mock session data from API."""
    return [
        {
            "Id": "session-1",
            "Client": "Emby Theater",
            "DeviceId": "device-abc",
            "DeviceName": "Living Room TV",
            "SupportsRemoteControl": True,
            "UserId": "user-123",
            "UserName": "TestUser",
        },
        {
            "Id": "session-2",
            "Client": "Emby Mobile",
            "DeviceId": "device-def",
            "DeviceName": "Phone",
            "SupportsRemoteControl": True,
        },
        {
            "Id": "session-3",
            "Client": "Emby Server",
            "DeviceId": "device-ghi",
            "DeviceName": "Server",
            "SupportsRemoteControl": False,  # Should be filtered out
        },
    ]


class TestCoordinatorInitialization:
    """Test coordinator initialization."""

    def test_coordinator_init(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Test coordinator initializes with correct parameters."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
            scan_interval=30,
        )

        assert coordinator.client is mock_emby_client
        assert coordinator.server_id == "server-123"
        assert coordinator.server_name == "Test Server"
        assert coordinator.update_interval == timedelta(seconds=30)
        assert coordinator.name == f"{DOMAIN}_server-123"

    def test_coordinator_default_scan_interval(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Test coordinator uses default scan interval."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        assert coordinator.update_interval == timedelta(seconds=DEFAULT_SCAN_INTERVAL)


class TestCoordinatorDataFetch:
    """Test coordinator data fetching."""

    @pytest.mark.asyncio
    async def test_fetch_sessions_success(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_session_data: list[dict],
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Test successful session data fetch."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(return_value=mock_session_data)
        mock_emby_client.metrics = MetricsCollector()

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        data = await coordinator._async_update_data()

        # Should have 2 sessions (the one without remote control filtered out)
        assert len(data) == 2
        assert "device-abc" in data
        assert "device-def" in data
        assert "device-ghi" not in data  # Filtered out

        stats = coordinator._metrics.get_coordinator_stats("sessions")
        assert stats is not None
        assert stats.update_count == 1
        assert stats.failure_count == 0

        # Verify parsed data
        session = data["device-abc"]
        assert session.device_name == "Living Room TV"
        assert session.client_name == "Emby Theater"

    @pytest.mark.asyncio
    async def test_fetch_sessions_empty(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Test handling empty sessions list."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(return_value=[])

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        data = await coordinator._async_update_data()
        assert data == {}

    @pytest.mark.asyncio
    async def test_fetch_sessions_connection_error(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Test connection error raises UpdateFailed."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(
            side_effect=EmbyConnectionError("Connection refused")
        )
        mock_emby_client.metrics = MetricsCollector()

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        with pytest.raises(UpdateFailed) as exc_info:
            await coordinator._async_update_data()
        assert "Failed to connect" in str(exc_info.value)
        stats = coordinator._metrics.get_coordinator_stats("sessions")
        assert stats is not None
        assert stats.update_count == 1
        assert stats.failure_count == 1

    @pytest.mark.asyncio
    async def test_fetch_sessions_auth_error(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Test authentication error raises UpdateFailed."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(
            side_effect=EmbyAuthenticationError("Invalid API key")
        )

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        with pytest.raises(UpdateFailed) as exc_info:
            await coordinator._async_update_data()
        assert "Error fetching sessions" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_fetch_sessions_parsing_error_skipped(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Test sessions with parsing errors are skipped."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        # One valid session, one with missing required fields
        mock_emby_client.async_get_sessions = AsyncMock(
            return_value=[
                {
                    "Id": "session-1",
                    "Client": "Emby Theater",
                    "DeviceId": "device-abc",
                    "DeviceName": "Living Room TV",
                    "SupportsRemoteControl": True,
                },
                {
                    # Missing required fields like DeviceId
                    "Id": "session-bad",
                    "Client": "Bad Client",
                    "SupportsRemoteControl": True,
                },
            ]
        )

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        sessions = await coordinator._async_update_data()

        assert set(sessions) == {"device-abc"}
        assert sessions["device-abc"].session_id == "session-1"

        await coordinator.async_refresh()
        assert coordinator.last_update_success is True
        assert coordinator.data is not None
        assert coordinator.data["device-abc"].session_id == "session-1"
        assert coordinator.transcoding_sessions is not None
        assert len(coordinator.transcoding_sessions) == 1
        assert next(iter(coordinator.transcoding_sessions.values())).session_id == "session-1"


class TestCoordinatorGetSession:
    """Test coordinator get_session helper."""

    @pytest.mark.asyncio
    async def test_get_session_exists(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_session_data: list[dict],
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Test getting existing session."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(return_value=mock_session_data)

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Fetch data using async_refresh which properly sets self.data
        await coordinator.async_refresh()

        session = coordinator.get_session("device-abc")
        assert session is not None
        assert session.device_name == "Living Room TV"

    @pytest.mark.asyncio
    async def test_get_session_not_exists(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_session_data: list[dict],
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Test getting non-existent session."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(return_value=mock_session_data)

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Fetch data first
        await coordinator._async_update_data()

        session = coordinator.get_session("device-xyz")
        assert session is None

    def test_get_session_no_data(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Test getting session when no data fetched yet."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # No data fetched yet
        session = coordinator.get_session("device-abc")
        assert session is None


class TestCoordinatorSessionTracking:
    """Test coordinator session addition/removal tracking."""

    @pytest.mark.asyncio
    async def test_new_session_logged(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test new sessions are logged."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(
            return_value=[
                {
                    "Id": "session-1",
                    "Client": "Emby Theater",
                    "DeviceId": "device-abc",
                    "DeviceName": "Living Room TV",
                    "SupportsRemoteControl": True,
                },
            ]
        )

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        with caplog.at_level("DEBUG"):
            await coordinator._async_update_data()

        assert "New session detected: Living Room TV" in caplog.text

    @pytest.mark.asyncio
    async def test_removed_session_logged(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test removed sessions are logged."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # First fetch with a session
        mock_emby_client.async_get_sessions = AsyncMock(
            return_value=[
                {
                    "Id": "session-1",
                    "Client": "Emby Theater",
                    "DeviceId": "device-abc",
                    "DeviceName": "Living Room TV",
                    "SupportsRemoteControl": True,
                },
            ]
        )
        await coordinator._async_update_data()

        # Second fetch without the session
        mock_emby_client.async_get_sessions = AsyncMock(return_value=[])

        with caplog.at_level("DEBUG"):
            await coordinator._async_update_data()

        assert "Session removed: device-abc" in caplog.text


class TestCoordinatorWebSocket:
    """Test coordinator WebSocket integration."""

    @pytest.fixture
    def mock_aiohttp_session(self) -> MagicMock:
        """Create a mock aiohttp session."""
        session = MagicMock()
        session.ws_connect = AsyncMock()
        return session

    @pytest.mark.asyncio
    async def test_setup_websocket(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_aiohttp_session: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Test WebSocket setup creates connection."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.host = "emby.local"
        mock_emby_client.port = 8096
        mock_emby_client.api_key = "test-key"
        mock_emby_client.ssl = False

        # Mock WebSocket that succeeds and stays connected
        mock_ws = AsyncMock()
        mock_ws.closed = False
        mock_ws.close = AsyncMock()
        mock_ws.send_str = AsyncMock()

        # Make it an async iterator that never yields (stays connected)
        async def infinite_wait() -> None:
            import asyncio

            await asyncio.sleep(1000)

        mock_ws.__aiter__ = lambda self: self
        mock_ws.__anext__ = lambda self: infinite_wait()
        mock_aiohttp_session.ws_connect = AsyncMock(return_value=mock_ws)

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Setup WebSocket
        await coordinator.async_setup_websocket(mock_aiohttp_session)

        assert coordinator.websocket is not None
        assert coordinator.websocket_enabled is True

    @pytest.mark.asyncio
    async def test_shutdown_websocket(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_aiohttp_session: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Test WebSocket shutdown closes connection."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.host = "emby.local"
        mock_emby_client.port = 8096
        mock_emby_client.api_key = "test-key"
        mock_emby_client.ssl = False

        # Mock WebSocket that succeeds and stays connected
        mock_ws = AsyncMock()
        mock_ws.closed = False
        mock_ws.close = AsyncMock()
        mock_ws.send_str = AsyncMock()

        # Make it an async iterator that never yields (stays connected)
        async def infinite_wait() -> None:
            import asyncio

            await asyncio.sleep(1000)

        mock_ws.__aiter__ = lambda self: self
        mock_ws.__anext__ = lambda self: infinite_wait()
        mock_aiohttp_session.ws_connect = AsyncMock(return_value=mock_ws)

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        await coordinator.async_setup_websocket(mock_aiohttp_session)
        await coordinator.async_shutdown_websocket()

        assert coordinator.websocket is None

    @pytest.mark.asyncio
    async def test_handle_sessions_message(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """Test handling Sessions message updates coordinator data."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(return_value=[])

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Initialize data first
        await coordinator.async_refresh()

        # Simulate receiving Sessions message via WebSocket
        sessions_data = [
            {
                "Id": "session-1",
                "Client": "Emby Theater",
                "DeviceId": "device-abc",
                "DeviceName": "Living Room TV",
                "SupportsRemoteControl": True,
            },
        ]

        coordinator._handle_websocket_message("Sessions", sessions_data)

        # Data should be updated
        assert coordinator.data is not None
        assert "device-abc" in coordinator.data

    @pytest.mark.asyncio
    async def test_handle_playback_started_message(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """Test handling PlaybackStarted triggers refresh."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(return_value=[])

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        await coordinator.async_refresh()
        mock_emby_client.async_get_sessions.reset_mock()

        # Simulate PlaybackStarted event
        coordinator._handle_websocket_message("PlaybackStarted", {"SessionId": "123"})

        # Should trigger a refresh
        mock_emby_client.async_get_sessions.assert_called_once()

    @pytest.mark.asyncio
    async def test_handle_playback_stopped_message(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """Test handling PlaybackStopped triggers refresh."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(return_value=[])

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        await coordinator.async_refresh()
        mock_emby_client.async_get_sessions.reset_mock()

        # Simulate PlaybackStopped event
        coordinator._handle_websocket_message("PlaybackStopped", {"SessionId": "123"})

        # Should trigger a refresh
        mock_emby_client.async_get_sessions.assert_called_once()

    @pytest.mark.asyncio
    async def test_websocket_connection_callback(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_aiohttp_session: MagicMock,
        mock_config_entry: EmbyConfigEntry,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test WebSocket connection state changes are logged."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.host = "emby.local"
        mock_emby_client.port = 8096
        mock_emby_client.api_key = "test-key"
        mock_emby_client.ssl = False

        # Mock WebSocket that succeeds and stays connected
        mock_ws = AsyncMock()
        mock_ws.closed = False
        mock_ws.close = AsyncMock()
        mock_ws.send_str = AsyncMock()

        # Make it an async iterator that never yields (stays connected)
        async def infinite_wait() -> None:
            import asyncio

            await asyncio.sleep(1000)

        mock_ws.__aiter__ = lambda self: self
        mock_ws.__anext__ = lambda self: infinite_wait()

        mock_aiohttp_session.ws_connect = AsyncMock(return_value=mock_ws)

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        with caplog.at_level("INFO"):
            await coordinator.async_setup_websocket(mock_aiohttp_session)

        assert "WebSocket connected" in caplog.text
        assert coordinator.websocket_enabled is True

    @pytest.mark.asyncio
    async def test_setup_websocket_connection_failure(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_aiohttp_session: MagicMock,
        mock_config_entry: EmbyConfigEntry,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test WebSocket setup handles connection failure."""
        import aiohttp

        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.host = "emby.local"
        mock_emby_client.port = 8096
        mock_emby_client.api_key = "test-key"
        mock_emby_client.ssl = False

        # Mock WebSocket that fails
        mock_aiohttp_session.ws_connect = AsyncMock(
            side_effect=aiohttp.ClientError("Connection refused")
        )

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        with caplog.at_level("WARNING"):
            await coordinator.async_setup_websocket(mock_aiohttp_session)

        assert coordinator.websocket_enabled is False
        assert "Failed to connect WebSocket" in caplog.text
        await coordinator.async_shutdown_websocket()

    @pytest.mark.asyncio
    async def test_handle_unknown_message_type(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test handling unknown WebSocket message type logs debug."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        with caplog.at_level("DEBUG"):
            coordinator._handle_websocket_message("UnknownType", {"data": "test"})

        assert "Unhandled WebSocket message type: UnknownType" in caplog.text

    @pytest.mark.asyncio
    async def test_handle_sessions_message_with_parsing_error(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test handling Sessions message with invalid session data."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(return_value=[])

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Initialize data first
        await coordinator.async_refresh()

        # Simulate receiving Sessions message with invalid data
        sessions_data = [
            {
                # Missing required fields
                "Id": "session-1",
                "Client": "Emby Theater",
                "DeviceName": "Bad Device",
                # Missing DeviceId which is required
            },
        ]

        with caplog.at_level("WARNING"):
            coordinator._handle_websocket_message("Sessions", sessions_data)

        assert "Failed to parse session data from WebSocket" in caplog.text

    @pytest.mark.asyncio
    async def test_handle_sessions_message_removes_session(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test handling Sessions message logs removed sessions."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(return_value=[])

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Initialize data first
        await coordinator.async_refresh()

        # Add a session via WebSocket
        sessions_data = [
            {
                "Id": "session-1",
                "Client": "Emby Theater",
                "DeviceId": "device-abc",
                "DeviceName": "Living Room TV",
                "SupportsRemoteControl": True,
            },
        ]
        coordinator._handle_websocket_message("Sessions", sessions_data)

        # Now remove the session by sending empty list
        with caplog.at_level("DEBUG"):
            coordinator._handle_websocket_message("Sessions", [])

        assert "Session removed: device-abc" in caplog.text

    @pytest.mark.asyncio
    async def test_websocket_disconnect_callback(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test WebSocket disconnect callback logs warning."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        with caplog.at_level("WARNING"):
            coordinator._handle_websocket_connection(False)

        assert "WebSocket disconnected from Emby server" in caplog.text

    @pytest.mark.asyncio
    async def test_websocket_receive_loop_no_websocket(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """Test receive loop returns early when websocket is None."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Websocket is None by default
        assert coordinator._websocket is None

        # Should return early without error
        await coordinator._async_websocket_receive_loop()

    @pytest.mark.asyncio
    async def test_websocket_receive_loop_exception(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test receive loop handles exceptions from websocket."""
        from unittest.mock import MagicMock as SyncMagicMock

        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Create a mock websocket that raises an exception
        mock_ws = SyncMagicMock()
        mock_ws.async_run_receive_loop = AsyncMock(side_effect=OSError("Connection lost"))
        mock_ws.async_disconnect = AsyncMock(side_effect=asyncio.CancelledError)

        coordinator._websocket = mock_ws
        coordinator._websocket_enabled = True

        with caplog.at_level("WARNING"), pytest.raises(asyncio.CancelledError):
            await coordinator._async_websocket_receive_loop()

        assert "WebSocket receive failed; will retry: OSError" in caplog.text
        assert "Connection lost" not in caplog.text


class TestCoordinatorHybridPolling:
    """Test coordinator hybrid polling mode."""

    @pytest.fixture
    def mock_aiohttp_session(self) -> MagicMock:
        """Create a mock aiohttp session."""
        session = MagicMock()
        session.ws_connect = AsyncMock()
        return session

    @pytest.mark.asyncio
    async def test_poll_interval_with_websocket(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_aiohttp_session: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """A handshake alone does not reduce the session polling interval."""
        from datetime import timedelta

        from custom_components.embymedia.const import DEFAULT_SCAN_INTERVAL
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.host = "emby.local"
        mock_emby_client.port = 8096
        mock_emby_client.api_key = "test-key"
        mock_emby_client.ssl = False

        # Mock WebSocket that succeeds and stays connected
        mock_ws = AsyncMock()
        mock_ws.closed = False
        mock_ws.close = AsyncMock()
        mock_ws.send_str = AsyncMock()

        # Make it an async iterator that never yields (stays connected)
        async def infinite_wait() -> None:
            import asyncio

            await asyncio.sleep(1000)

        mock_ws.__aiter__ = lambda self: self
        mock_ws.__anext__ = lambda self: infinite_wait()

        mock_aiohttp_session.ws_connect = AsyncMock(return_value=mock_ws)

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        await coordinator.async_setup_websocket(mock_aiohttp_session)

        assert coordinator.update_interval == timedelta(seconds=DEFAULT_SCAN_INTERVAL)
        await coordinator.async_shutdown_websocket()

    @pytest.mark.asyncio
    async def test_poll_interval_without_websocket(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """Test normal polling interval without WebSocket."""
        from datetime import timedelta

        from custom_components.embymedia.const import DEFAULT_SCAN_INTERVAL
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # No WebSocket setup, should use default interval
        assert coordinator.update_interval == timedelta(seconds=DEFAULT_SCAN_INTERVAL)

    @pytest.mark.asyncio
    async def test_poll_interval_on_websocket_disconnect(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_aiohttp_session: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Test REST polling resumes when the subscribed socket disconnects."""
        from datetime import timedelta

        from custom_components.embymedia.const import DEFAULT_SCAN_INTERVAL
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.host = "emby.local"
        mock_emby_client.port = 8096
        mock_emby_client.api_key = "test-key"
        mock_emby_client.ssl = False

        # Mock WebSocket that succeeds and stays connected
        mock_ws = AsyncMock()
        mock_ws.closed = False
        mock_ws.close = AsyncMock()
        mock_ws.send_str = AsyncMock()

        # Make it an async iterator that never yields (stays connected)
        async def infinite_wait() -> None:
            import asyncio

            await asyncio.sleep(1000)

        mock_ws.__aiter__ = lambda self: self
        mock_ws.__anext__ = lambda self: infinite_wait()
        mock_aiohttp_session.ws_connect = AsyncMock(return_value=mock_ws)

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        await coordinator.async_setup_websocket(mock_aiohttp_session)

        for _ in range(coordinator.WEBSOCKET_STABLE_THRESHOLD):
            coordinator._handle_websocket_message("Sessions", [])
        assert coordinator.update_interval is None

        # Simulate WebSocket disconnect callback
        coordinator._handle_websocket_connection(False)

        # Should revert to default interval
        assert coordinator.update_interval == timedelta(seconds=DEFAULT_SCAN_INTERVAL)
        await coordinator.async_shutdown_websocket()

    @pytest.mark.asyncio
    async def test_poll_interval_restores_on_reconnect(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """The coordinator keeps REST polling until fresh snapshots arrive after reconnect."""
        from datetime import timedelta

        from custom_components.embymedia.const import DEFAULT_SCAN_INTERVAL
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Simulate WebSocket reconnect
        coordinator._handle_websocket_connection(True)

        assert coordinator.update_interval == timedelta(seconds=DEFAULT_SCAN_INTERVAL)

    @pytest.mark.asyncio
    async def test_fallback_to_polling_logged(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_aiohttp_session: MagicMock,
        mock_config_entry: EmbyConfigEntry,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test fallback to polling is logged."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.host = "emby.local"
        mock_emby_client.port = 8096
        mock_emby_client.api_key = "test-key"
        mock_emby_client.ssl = False

        # Mock WebSocket that succeeds
        mock_ws = AsyncMock()
        mock_ws.closed = False
        mock_ws.close = AsyncMock()
        mock_aiohttp_session.ws_connect = AsyncMock(return_value=mock_ws)

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        await coordinator.async_setup_websocket(mock_aiohttp_session)

        with caplog.at_level("WARNING"):
            coordinator._handle_websocket_connection(False)

        assert "Using polling fallback" in caplog.text

    @pytest.mark.asyncio
    async def test_subscription_logged(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test completed subscription is logged on connect."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        with caplog.at_level("INFO"):
            coordinator._handle_websocket_connection(True)

        assert "connected and subscribed" in caplog.text


class TestCoordinatorServerEvents:
    """Test coordinator handling of server events."""

    @pytest.mark.asyncio
    async def test_handle_server_restarting(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test handling ServerRestarting event."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        with caplog.at_level("INFO"):
            coordinator._handle_websocket_message("ServerRestarting", None)

        assert "Server is restarting" in caplog.text

    @pytest.mark.asyncio
    async def test_handle_server_shutting_down(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test handling ServerShuttingDown event."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        with caplog.at_level("WARNING"):
            coordinator._handle_websocket_message("ServerShuttingDown", None)

        assert "Server is shutting down" in caplog.text

    @pytest.mark.asyncio
    async def test_handle_session_ended(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """Test handling SessionEnded event triggers refresh."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(return_value=[])

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        await coordinator.async_refresh()
        mock_emby_client.async_get_sessions.reset_mock()

        # Simulate SessionEnded event
        coordinator._handle_websocket_message("SessionEnded", {"SessionId": "123"})

        # Should trigger a refresh
        mock_emby_client.async_get_sessions.assert_called_once()


class TestCoordinatorUserIdProperty:
    """Test user_id property."""

    def test_user_id_property(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """Test user_id property returns configured user ID."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
            user_id="test-user-123",
        )

        assert coordinator.user_id == "test-user-123"

    def test_user_id_property_none(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """Test user_id property returns None when not configured."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        assert coordinator.user_id is None


class TestCoordinatorRecovery:
    """Test coordinator recovery logic."""

    @pytest.mark.asyncio
    async def test_recovery_after_max_failures(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """Test recovery is attempted after max consecutive failures."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(
            side_effect=EmbyConnectionError("Connection failed")
        )
        mock_emby_client.async_get_server_info = AsyncMock(return_value={"Id": "server-123"})

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Simulate consecutive failures up to max (default is 5)
        for _ in range(5):
            with contextlib.suppress(Exception):
                await coordinator._async_update_data()

        # Should have attempted recovery (called async_get_server_info)
        mock_emby_client.async_get_server_info.assert_called()

    @pytest.mark.asyncio
    async def test_cached_data_on_connection_error(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """#404: a connection error raises UpdateFailed even with cached data."""
        from homeassistant.helpers.update_coordinator import UpdateFailed

        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator
        from custom_components.embymedia.models import EmbySession

        cached_session = EmbySession(
            session_id="sess-1",
            device_id="device-1",
            device_name="Test Device",
            client_name="Test Client",
        )

        mock_emby_client.async_get_sessions = AsyncMock(
            side_effect=EmbyConnectionError("Connection failed")
        )

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )
        # Set cached data
        coordinator.data = {"device-1": cached_session}

        with pytest.raises(UpdateFailed):
            await coordinator._async_update_data()

        # The cache is retained, not returned as a successful update
        assert coordinator.data == {"device-1": cached_session}

    @pytest.mark.asyncio
    async def test_attempt_recovery_success(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test recovery attempt succeeds."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_server_info = AsyncMock(return_value={"Id": "server-123"})

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )
        coordinator._consecutive_failures = 5

        with caplog.at_level("INFO"):
            await coordinator._attempt_recovery()

        assert "Recovery successful" in caplog.text

    @pytest.mark.asyncio
    async def test_attempt_recovery_failure(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test recovery attempt fails."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_server_info = AsyncMock(
            side_effect=EmbyConnectionError("Still unreachable")
        )

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )
        coordinator._consecutive_failures = 5

        with caplog.at_level("WARNING"):
            await coordinator._attempt_recovery()

        assert "Recovery failed" in caplog.text

    @pytest.mark.asyncio
    async def test_attempt_recovery_with_websocket(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """REST recovery probes REST without waiting for the WebSocket supervisor."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_server_info = AsyncMock(return_value={"Id": "server-123"})

        mock_websocket = MagicMock()
        mock_websocket.async_start_reconnect_loop = AsyncMock()

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )
        coordinator._consecutive_failures = 5
        coordinator._websocket = mock_websocket

        await coordinator._attempt_recovery()

        mock_websocket.async_start_reconnect_loop.assert_not_called()
        mock_emby_client.async_get_server_info.assert_awaited_once()


class TestCoordinatorPlaybackEvents:
    """Test playback event firing."""

    @pytest.mark.asyncio
    async def test_playback_started_event(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """Test playback_started event is fired when media starts."""
        from homeassistant.helpers import entity_registry as er

        from custom_components.embymedia.const import DOMAIN
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator
        from custom_components.embymedia.models import EmbySession

        mock_emby_client.async_get_sessions = AsyncMock(return_value=[])

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Create entity for device
        entity_reg = er.async_get(hass)
        entity_reg.async_get_or_create(
            "media_player",
            DOMAIN,
            "server-123_device-1",
        )

        # Track events
        events: list[dict] = []
        hass.bus.async_listen(f"{DOMAIN}_event", lambda e: events.append(e.data))

        # Old state: nothing playing
        old_session = EmbySession(
            session_id="sess-1",
            device_id="device-1",
            device_name="Test Device",
            client_name="Test Client",
            now_playing=None,
        )
        coordinator._previous_sessions = {"device-1"}
        coordinator.data = {"device-1": old_session}

        # Process new state: something playing
        coordinator._process_sessions_data(
            [
                {
                    "Id": "sess-1",
                    "DeviceId": "device-1",
                    "DeviceName": "Test Device",
                    "Client": "Test Client",
                    "SupportsRemoteControl": True,
                    "NowPlayingItem": {
                        "Id": "item-1",
                        "Name": "Test Movie",
                        "Type": "Movie",
                    },
                }
            ]
        )

        await hass.async_block_till_done()

        # Should have fired playback_started event with extra data
        started_events = [e for e in events if e.get("type") == "playback_started"]
        assert len(started_events) >= 1
        assert started_events[0].get("media_content_id") == "item-1"
        assert started_events[0].get("media_title") == "Test Movie"

    @pytest.mark.asyncio
    async def test_playback_stopped_event(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """Test playback_stopped event is fired when media stops."""
        from homeassistant.helpers import entity_registry as er

        from custom_components.embymedia.const import DOMAIN
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator
        from custom_components.embymedia.models import EmbyMediaItem, EmbySession, MediaType

        mock_emby_client.async_get_sessions = AsyncMock(return_value=[])

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Create entity for device
        entity_reg = er.async_get(hass)
        entity_reg.async_get_or_create(
            "media_player",
            DOMAIN,
            "server-123_device-1",
        )

        # Track events
        events: list[dict] = []
        hass.bus.async_listen(f"{DOMAIN}_event", lambda e: events.append(e.data))

        # Old state: playing something
        old_session = EmbySession(
            session_id="sess-1",
            device_id="device-1",
            device_name="Test Device",
            client_name="Test Client",
            now_playing=EmbyMediaItem(
                item_id="item-1",
                name="Test Movie",
                media_type=MediaType.MOVIE,
            ),
        )
        coordinator._previous_sessions = {"device-1"}
        coordinator.data = {"device-1": old_session}

        # Process new state: nothing playing
        coordinator._process_sessions_data(
            [
                {
                    "Id": "sess-1",
                    "DeviceId": "device-1",
                    "DeviceName": "Test Device",
                    "Client": "Test Client",
                    "SupportsRemoteControl": True,
                }
            ]
        )

        await hass.async_block_till_done()

        # Should have fired playback_stopped event
        stopped_events = [e for e in events if e.get("type") == "playback_stopped"]
        assert len(stopped_events) >= 1

    @pytest.mark.asyncio
    async def test_media_changed_event(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """Test media_changed event is fired when media changes."""
        from homeassistant.helpers import entity_registry as er

        from custom_components.embymedia.const import DOMAIN
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator
        from custom_components.embymedia.models import EmbyMediaItem, EmbySession, MediaType

        mock_emby_client.async_get_sessions = AsyncMock(return_value=[])

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Create entity for device
        entity_reg = er.async_get(hass)
        entity_reg.async_get_or_create(
            "media_player",
            DOMAIN,
            "server-123_device-1",
        )

        # Track events
        events: list[dict] = []
        hass.bus.async_listen(f"{DOMAIN}_event", lambda e: events.append(e.data))

        # Old state: playing movie 1
        old_session = EmbySession(
            session_id="sess-1",
            device_id="device-1",
            device_name="Test Device",
            client_name="Test Client",
            now_playing=EmbyMediaItem(
                item_id="item-1",
                name="Test Movie 1",
                media_type=MediaType.MOVIE,
            ),
        )
        coordinator._previous_sessions = {"device-1"}
        coordinator.data = {"device-1": old_session}

        # Process new state: playing movie 2 (different item)
        coordinator._process_sessions_data(
            [
                {
                    "Id": "sess-1",
                    "DeviceId": "device-1",
                    "DeviceName": "Test Device",
                    "Client": "Test Client",
                    "SupportsRemoteControl": True,
                    "NowPlayingItem": {
                        "Id": "item-2",
                        "Name": "Test Movie 2",
                        "Type": "Movie",
                    },
                }
            ]
        )

        await hass.async_block_till_done()

        # Should have fired media_changed event
        changed_events = [e for e in events if e.get("type") == "media_changed"]
        assert len(changed_events) >= 1

    @pytest.mark.asyncio
    async def test_playback_paused_resumed_events(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
    ) -> None:
        """Test playback_paused and playback_resumed events."""
        from homeassistant.helpers import entity_registry as er

        from custom_components.embymedia.const import DOMAIN
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator
        from custom_components.embymedia.models import (
            EmbyMediaItem,
            EmbyPlaybackState,
            EmbySession,
            MediaType,
        )

        mock_emby_client.async_get_sessions = AsyncMock(return_value=[])

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Create entity for device
        entity_reg = er.async_get(hass)
        entity_reg.async_get_or_create(
            "media_player",
            DOMAIN,
            "server-123_device-1",
        )

        # Track events
        events: list[dict] = []
        hass.bus.async_listen(f"{DOMAIN}_event", lambda e: events.append(e.data))

        # Old state: playing (not paused)
        old_session = EmbySession(
            session_id="sess-1",
            device_id="device-1",
            device_name="Test Device",
            client_name="Test Client",
            now_playing=EmbyMediaItem(
                item_id="item-1",
                name="Test Movie",
                media_type=MediaType.MOVIE,
            ),
            play_state=EmbyPlaybackState(is_paused=False),
        )
        coordinator._previous_sessions = {"device-1"}
        coordinator.data = {"device-1": old_session}

        # Process new state: paused
        coordinator._process_sessions_data(
            [
                {
                    "Id": "sess-1",
                    "DeviceId": "device-1",
                    "DeviceName": "Test Device",
                    "Client": "Test Client",
                    "SupportsRemoteControl": True,
                    "NowPlayingItem": {
                        "Id": "item-1",
                        "Name": "Test Movie",
                        "Type": "Movie",
                    },
                    "PlayState": {
                        "IsPaused": True,
                    },
                }
            ]
        )

        await hass.async_block_till_done()

        # Should have fired playback_paused event
        paused_events = [e for e in events if e.get("type") == "playback_paused"]
        assert len(paused_events) >= 1

        # Reset events and update old state
        events.clear()
        coordinator.data = {
            "device-1": EmbySession(
                session_id="sess-1",
                device_id="device-1",
                device_name="Test Device",
                client_name="Test Client",
                now_playing=EmbyMediaItem(
                    item_id="item-1",
                    name="Test Movie",
                    media_type=MediaType.MOVIE,
                ),
                play_state=EmbyPlaybackState(is_paused=True),
            )
        }

        # Process resumed state
        coordinator._process_sessions_data(
            [
                {
                    "Id": "sess-1",
                    "DeviceId": "device-1",
                    "DeviceName": "Test Device",
                    "Client": "Test Client",
                    "SupportsRemoteControl": True,
                    "NowPlayingItem": {
                        "Id": "item-1",
                        "Name": "Test Movie",
                        "Type": "Movie",
                    },
                    "PlayState": {
                        "IsPaused": False,
                    },
                }
            ]
        )

        await hass.async_block_till_done()

        # Should have fired playback_resumed event
        resumed_events = [e for e in events if e.get("type") == "playback_resumed"]
        assert len(resumed_events) >= 1


class TestCoordinatorTranscodingTelemetry:
    """Telemetry includes sessions filtered from media-player entities."""

    @pytest.mark.asyncio
    async def test_transcoding_sessions_include_filtered_sessions(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Keep telemetry from sessions without remote control."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_emby_client.async_get_sessions = AsyncMock(
            return_value=[
                {
                    "Id": "session-filtered",
                    "Client": "Emby Theater",
                    "DeviceId": "device-filtered",
                    "DeviceName": "Filtered Device",
                    "SupportsRemoteControl": False,
                    "TranscodingInfo": {
                        "IsVideoDirect": False,
                        "VideoCodec": "h264",
                        "VideoDecoderIsHardware": True,
                        "VideoEncoderIsHardware": True,
                    },
                }
            ]
        )
        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        try:
            await coordinator.async_refresh()
            entities = coordinator.data

            assert entities == {}
            assert coordinator.transcoding_sessions is not None
            assert (
                next(iter(coordinator.transcoding_sessions.values())).transcoding_class
                == "full_hardware"
            )

            # A telemetry-only change for an ignored session still publishes so
            # server-level sensors receive coordinator listener callbacks.
            listener = MagicMock()
            coordinator.async_add_listener(listener)
            mock_emby_client.async_get_sessions.return_value = [
                {
                    "Id": "session-filtered",
                    "Client": "Emby Theater",
                    "DeviceId": "device-filtered",
                    "DeviceName": "Filtered Device",
                    "SupportsRemoteControl": False,
                    "TranscodingInfo": {
                        "IsVideoDirect": False,
                        "VideoCodec": "h264",
                        "VideoDecoderIsHardware": False,
                        "VideoEncoderIsHardware": True,
                    },
                }
            ]
            await coordinator.async_refresh()
            assert listener.call_count == 1

            coordinator.last_update_success = False
            assert coordinator.transcoding_sessions is None
        finally:
            await coordinator.async_shutdown()

    @pytest.mark.asyncio
    async def test_same_device_distinct_sessions_keep_transcoding_telemetry(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Retain all same-device sessions regardless of source ordering."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        def frame(session_id: str, hardware: bool, remote: bool = False) -> dict[str, object]:
            return {
                "Id": session_id,
                "Client": "Emby Theater",
                "DeviceId": "shared-device",
                "DeviceName": "Shared Device",
                "SupportsRemoteControl": remote,
                "TranscodingInfo": {
                    "IsVideoDirect": False,
                    "VideoCodec": "h264",
                    "VideoDecoderIsHardware": hardware,
                    "VideoEncoderIsHardware": hardware,
                },
            }

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )
        try:
            software = frame("session-software", False)
            hardware = frame("session-hardware", True)

            mock_emby_client.async_get_sessions = AsyncMock(return_value=[software, hardware])
            await coordinator.async_refresh()
            assert coordinator.transcoding_sessions is not None
            assert {item.session_id for item in coordinator.transcoding_sessions.values()} == {
                "session-software",
                "session-hardware",
            }
            assert (
                sum(s.has_transcoding_info for s in coordinator.transcoding_sessions.values()) == 2
            )

            # REST order changes must not drop either independent session.
            mock_emby_client.async_get_sessions.return_value = [hardware, software]
            await coordinator.async_refresh()
            assert coordinator.transcoding_sessions is not None
            assert {s.transcoding_class for s in coordinator.transcoding_sessions.values()} == {
                "software",
                "full_hardware",
            }
            assert (
                sum(s.has_transcoding_info for s in coordinator.transcoding_sessions.values()) == 2
            )

            # WebSocket path preserves session IDs too, in either order.
            coordinator._process_sessions_data([software, hardware])
            first = coordinator.transcoding_sessions
            coordinator._process_sessions_data([hardware, software])
            second = coordinator.transcoding_sessions
            assert first is not None and second is not None
            assert first == second
            assert {item.session_id: item.transcoding_class for item in second.values()} == {
                "session-software": "software",
                "session-hardware": "full_hardware",
            }

            changed_software = frame("session-software", True)
            changed_hardware = frame("session-hardware", False)
            listener = MagicMock()
            coordinator.async_add_listener(listener)
            coordinator._process_sessions_data([changed_software, changed_hardware])
            assert listener.call_count == 1
            assert {
                item.session_id: item.transcoding_class
                for item in coordinator.transcoding_sessions.values()
            } == {
                "session-software": "full_hardware",
                "session-hardware": "software",
            }
        finally:
            await coordinator.async_shutdown()

    @pytest.mark.asyncio
    async def test_websocket_telemetry_only_change_notifies_global_only(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Publish transcode class changes without notifying device listeners."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )
        try:
            frame = {
                "Id": "session-1",
                "Client": "Emby Theater",
                "DeviceId": "device-1",
                "DeviceName": "Living Room",
                "SupportsRemoteControl": True,
                "TranscodingInfo": {
                    "IsVideoDirect": False,
                    "VideoCodec": "h264",
                    "VideoDecoderIsHardware": True,
                    "VideoEncoderIsHardware": True,
                },
            }
            coordinator._process_sessions_data([frame])
            global_listener = MagicMock()
            device_listener = MagicMock()
            coordinator.async_add_listener(global_listener)
            coordinator.async_add_listener(device_listener, context=frozenset({"device-1"}))

            changed = {
                **frame,
                "TranscodingInfo": {**frame["TranscodingInfo"], "VideoEncoderIsHardware": False},
            }
            coordinator._process_sessions_data([changed])

            assert coordinator.data["device-1"].transcoding_class == "mixed"
            global_listener.assert_called_once()
            device_listener.assert_not_called()
            assert coordinator.data["device-1"].transcoding_class == "mixed"

            # An identical snapshot after the telemetry update is not publishable.
            assert not coordinator._has_publishable_change(coordinator.data, coordinator.data)
            assert (
                next(
                    session
                    for session in coordinator.transcoding_sessions.values()
                    if session.session_id == "session-1"
                ).transcoding_class
                == "mixed"
            )
        finally:
            await coordinator.async_shutdown()

    @pytest.mark.asyncio
    async def test_poll_telemetry_change_publishes_current_entity_snapshot(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """A telemetry-only poll must not leave coordinator data stale."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        def frame(hardware: bool) -> dict[str, object]:
            return {
                "Id": "session-1",
                "Client": "Emby Theater",
                "DeviceId": "device-1",
                "DeviceName": "Living Room",
                "SupportsRemoteControl": True,
                "TranscodingInfo": {
                    "IsVideoDirect": False,
                    "VideoCodec": "h264",
                    "VideoDecoderIsHardware": hardware,
                    "VideoEncoderIsHardware": hardware,
                },
            }

        mock_emby_client.async_get_sessions = AsyncMock(return_value=[frame(True)])
        coordinator = EmbyDataUpdateCoordinator(
            hass, mock_emby_client, "server", "Server", mock_config_entry
        )
        await coordinator.async_refresh()
        mock_emby_client.async_get_sessions.return_value = [frame(False)]
        await coordinator.async_refresh()

        assert coordinator.data["device-1"].transcoding_class == "software"
        assert (
            next(
                session
                for session in coordinator.transcoding_sessions.values()
                if session.session_id == "session-1"
            ).transcoding_class
            == "software"
        )

    @pytest.mark.asyncio
    async def test_websocket_parse_failure_does_not_publish_partial_transcode_count(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """A malformed WS session leaves the previous telemetry snapshot intact."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coordinator = EmbyDataUpdateCoordinator(
            hass, mock_emby_client, "server", "Server", mock_config_entry
        )
        good = {
            "Id": "transcoding",
            "Client": "Emby Theater",
            "DeviceId": "device-1",
            "DeviceName": "Device",
            "SupportsRemoteControl": False,
            "UserId": "user-1",
            "NowPlayingItem": {"Id": "item-1", "Name": "Movie"},
            "PlayState": {"PositionTicks": 10_000_000, "IsPaused": False},
            "TranscodingInfo": {
                "IsVideoDirect": False,
                "VideoCodec": "h264",
                "VideoDecoderIsHardware": False,
                "VideoEncoderIsHardware": False,
            },
        }
        coordinator._process_sessions_data([good])
        before = coordinator.transcoding_sessions
        playback_before = coordinator._playback_sessions.copy()
        watch_before = coordinator._user_watch_times.copy()
        malformed = {
            **good,
            "Id": "broken",
            "DeviceId": "device-2",
            "NowPlayingItem": {"Name": "missing id"},
        }

        coordinator._process_sessions_data([good, malformed])

        assert coordinator.transcoding_sessions == before
        assert coordinator._playback_sessions == playback_before
        assert coordinator._user_watch_times == watch_before

    async def test_poll_telemetry_preserves_duplicate_and_blank_session_ids(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Telemetry keys distinguish duplicate and missing Emby IDs."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        def frame(device: str, session_id: str) -> dict[str, object]:
            return {
                "Id": session_id,
                "Client": "Emby Theater",
                "DeviceId": device,
                "DeviceName": device,
                "SupportsRemoteControl": False,
                "TranscodingInfo": {
                    "IsVideoDirect": False,
                    "VideoCodec": "h264",
                    "VideoDecoderIsHardware": False,
                    "VideoEncoderIsHardware": False,
                },
            }

        mock_emby_client.async_get_sessions = AsyncMock(
            return_value=[
                frame("one", "duplicate"),
                frame("two", "duplicate"),
                frame("two", "duplicate"),
                frame("two", "duplicate"),
                frame("five", ""),
                frame("six", ""),
            ]
        )
        coordinator = EmbyDataUpdateCoordinator(
            hass, mock_emby_client, "server", "Server", mock_config_entry
        )
        await coordinator.async_refresh()
        assert set(coordinator.transcoding_sessions) == {
            "duplicate",
            "duplicate#device:two",
            "duplicate#device:two#2",
            "duplicate#device:two#3",
            "device:five",
            "device:six",
        }
        assert len(coordinator.transcoding_sessions) == 6
        assert (
            sum(item.has_transcoding_info for item in coordinator.transcoding_sessions.values())
            == 6
        )

    @pytest.mark.asyncio
    async def test_poll_parse_failure_skips_malformed_session_and_keeps_valid_telemetry(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """A malformed row is skipped while valid telemetry remains available."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        valid = {
            "Id": "transcoding",
            "Client": "Emby Theater",
            "DeviceId": "device-1",
            "DeviceName": "Device",
            "SupportsRemoteControl": False,
            "TranscodingInfo": {
                "IsVideoDirect": False,
                "VideoCodec": "h264",
                "VideoDecoderIsHardware": False,
                "VideoEncoderIsHardware": False,
            },
        }
        malformed = {
            **valid,
            "Id": "broken",
            "DeviceId": "device-2",
            "NowPlayingItem": {"Name": "missing id"},
        }
        mock_emby_client.async_get_sessions = AsyncMock(return_value=[valid])
        coordinator = EmbyDataUpdateCoordinator(
            hass, mock_emby_client, "server", "Server", mock_config_entry
        )
        try:
            await coordinator.async_refresh()
            previous = coordinator.transcoding_sessions
            listener_observations: list[dict[str, object] | None] = []
            coordinator.async_add_listener(
                lambda: listener_observations.append(
                    {
                        "success": coordinator.last_update_success,
                        "telemetry": coordinator.transcoding_sessions,
                    }
                )
            )

            mock_emby_client.async_get_sessions.return_value = [valid, malformed]
            await coordinator.async_refresh()

            assert coordinator.last_update_success
            assert coordinator._transcoding_sessions == previous
            assert coordinator.transcoding_sessions is not None
            assert len(coordinator.transcoding_sessions) == 1
            assert next(iter(coordinator.transcoding_sessions.values())).session_id == "transcoding"
            assert listener_observations == []
        finally:
            await coordinator.async_shutdown()


class TestCoordinatorIgnoreWebPlayers:
    """Test coordinator ignore web players feature."""

    @pytest.fixture
    def mock_config_entry_ignore_web(
        self,
        hass: HomeAssistant,
    ) -> EmbyConfigEntry:
        """Create a mock config entry with ignore_web_players enabled."""
        from custom_components.embymedia.const import CONF_IGNORE_WEB_PLAYERS

        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                "host": "emby.local",
                "port": 8096,
                CONF_API_KEY: "test-api-key",
            },
            options={CONF_IGNORE_WEB_PLAYERS: True},
            unique_id="server-ignore-web",
        )
        entry.add_to_hass(hass)
        return entry  # type: ignore[return-value]

    @pytest.mark.asyncio
    async def test_web_players_filtered_when_enabled(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry_ignore_web: EmbyConfigEntry,
    ) -> None:
        """Test web browser players are filtered when option is enabled."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        # Session data with mix of regular and web browser clients
        session_data = [
            {
                "Id": "session-1",
                "Client": "Emby Theater",
                "DeviceId": "device-regular",
                "DeviceName": "Living Room TV",
                "SupportsRemoteControl": True,
            },
            {
                "Id": "session-2",
                "Client": "Emby Web",
                "DeviceId": "device-web",
                "DeviceName": "Chrome Browser",
                "SupportsRemoteControl": True,
            },
            {
                "Id": "session-3",
                "Client": "Chrome",
                "DeviceId": "device-chrome",
                "DeviceName": "Desktop",
                "SupportsRemoteControl": True,
            },
        ]
        mock_emby_client.async_get_sessions = AsyncMock(return_value=session_data)

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-ignore-web",
            server_name="Test Server",
            config_entry=mock_config_entry_ignore_web,
        )

        data = await coordinator._async_update_data()

        # Should only have the regular client, web players filtered
        assert len(data) == 1
        assert "device-regular" in data
        assert "device-web" not in data
        assert "device-chrome" not in data

    @pytest.mark.asyncio
    async def test_web_players_not_filtered_when_disabled(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
    ) -> None:
        """Test web browser players are NOT filtered when option is disabled."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        # Session data with mix of regular and web browser clients
        session_data = [
            {
                "Id": "session-1",
                "Client": "Emby Theater",
                "DeviceId": "device-regular",
                "DeviceName": "Living Room TV",
                "SupportsRemoteControl": True,
            },
            {
                "Id": "session-2",
                "Client": "Emby Web",
                "DeviceId": "device-web",
                "DeviceName": "Chrome Browser",
                "SupportsRemoteControl": True,
            },
        ]
        mock_emby_client.async_get_sessions = AsyncMock(return_value=session_data)

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        data = await coordinator._async_update_data()

        # Should have both clients since filtering is disabled
        assert len(data) == 2
        assert "device-regular" in data
        assert "device-web" in data

    @pytest.mark.asyncio
    async def test_ignore_web_players_property(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: EmbyConfigEntry,
        mock_config_entry_ignore_web: EmbyConfigEntry,
    ) -> None:
        """Test ignore_web_players property reflects config."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        # Coordinator with option disabled
        coordinator_disabled = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )
        assert coordinator_disabled.ignore_web_players is False

        # Coordinator with option enabled
        coordinator_enabled = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-ignore-web",
            server_name="Test Server",
            config_entry=mock_config_entry_ignore_web,
        )
        assert coordinator_enabled.ignore_web_players is True

    @pytest.mark.asyncio
    async def test_various_web_browser_clients_detected(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry_ignore_web: EmbyConfigEntry,
    ) -> None:
        """Test various web browser client names are properly detected."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        # Test all web browser client names
        browser_clients = [
            "Emby Web",
            "Emby Mobile Web",
            "Chrome",
            "Firefox",
            "Safari",
            "Edge",
            "Microsoft Edge",
            "Opera",
            "Brave",
            "Vivaldi",
            "Internet Explorer",
        ]

        for idx, client_name in enumerate(browser_clients):
            session_data = [
                {
                    "Id": f"session-{idx}",
                    "Client": client_name,
                    "DeviceId": f"device-{idx}",
                    "DeviceName": f"Device {idx}",
                    "SupportsRemoteControl": True,
                },
            ]
            mock_emby_client.async_get_sessions = AsyncMock(return_value=session_data)

            coordinator = EmbyDataUpdateCoordinator(
                hass=hass,
                client=mock_emby_client,
                server_id="server-ignore-web",
                server_name="Test Server",
                config_entry=mock_config_entry_ignore_web,
            )

            data = await coordinator._async_update_data()

            # All web browser clients should be filtered
            assert len(data) == 0, f"Client '{client_name}' should be filtered"


class TestDiscoveryCacheInvalidation:
    """Tests for discovery cache invalidation via coordinator."""

    @pytest.mark.asyncio
    async def test_invalidate_discovery_cache_for_user_no_runtime_data(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Test invalidation handles missing runtime_data gracefully."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        # Mock config_entry without runtime_data
        mock_config_entry.runtime_data = None

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Should not raise - handles missing runtime_data
        coordinator._invalidate_discovery_cache_for_user("user-123")

    @pytest.mark.asyncio
    async def test_invalidate_discovery_cache_for_user_no_discovery_coordinators(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Test invalidation handles missing discovery_coordinators gracefully."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        # Mock runtime_data without discovery_coordinators
        mock_config_entry.runtime_data = MagicMock()
        mock_config_entry.runtime_data.discovery_coordinators = None

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Should not raise - handles missing discovery_coordinators
        coordinator._invalidate_discovery_cache_for_user("user-123")

    @pytest.mark.asyncio
    async def test_invalidate_all_discovery_caches_no_runtime_data(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Test all-user invalidation handles missing runtime_data gracefully."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_config_entry.runtime_data = None

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Should not raise
        coordinator._invalidate_all_discovery_caches()

    @pytest.mark.asyncio
    async def test_invalidate_all_discovery_caches_no_discovery_coordinators(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Test all-user invalidation handles missing coordinators gracefully."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_config_entry.runtime_data = MagicMock()
        mock_config_entry.runtime_data.discovery_coordinators = None

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        # Should not raise
        coordinator._invalidate_all_discovery_caches()

    @pytest.mark.asyncio
    async def test_invalidate_discovery_cache_calls_coordinator(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Test that invalidation calls the discovery coordinator method."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_discovery_coordinator = MagicMock()
        mock_config_entry.runtime_data = MagicMock()
        mock_config_entry.runtime_data.discovery_coordinators = {
            "user-123": mock_discovery_coordinator
        }

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        coordinator._invalidate_discovery_cache_for_user("user-123")

        mock_discovery_coordinator.invalidate_cache_for_user.assert_called_once_with("user-123")

    @pytest.mark.asyncio
    async def test_invalidate_all_discovery_caches_calls_all_coordinators(
        self,
        hass: HomeAssistant,
        mock_emby_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Test that all-user invalidation calls all discovery coordinators."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_coordinator_1 = MagicMock()
        mock_coordinator_2 = MagicMock()
        mock_config_entry.runtime_data = MagicMock()
        mock_config_entry.runtime_data.discovery_coordinators = {
            "user-1": mock_coordinator_1,
            "user-2": mock_coordinator_2,
        }

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=mock_emby_client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        coordinator._invalidate_all_discovery_caches()

        mock_coordinator_1.on_library_changed.assert_called_once()
        mock_coordinator_2.on_library_changed.assert_called_once()
