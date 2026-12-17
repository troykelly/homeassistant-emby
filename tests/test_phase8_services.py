"""Tests for Phase 8.2 & 8.3: Remote Control and Library Management Services."""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.embymedia.const import DOMAIN
from tests.ha_test_support import MockConfigEntry

from .conftest import setup_mock_emby_client


@pytest.fixture
def mock_coordinator() -> MagicMock:
    """Create a mock coordinator with client."""
    coordinator = MagicMock()
    coordinator.client = MagicMock()
    coordinator.user_id = "user-123"
    coordinator.data = {}
    return coordinator


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Create mock config entry for service tests."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            "host": "emby.local",
            "port": 8096,
            "api_key": "test-key",
            "user_id": "user-123",
        },
        unique_id="server-123",
    )


@pytest.fixture
async def setup_emby(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> AsyncIterator[None]:
    """Load and unload an Emby entry without an HTTP or WebSocket connection."""
    mock_config_entry.add_to_hass(hass)
    with (
        patch("custom_components.embymedia.EmbyClient", autospec=True) as client_class,
        patch(
            "custom_components.embymedia.coordinator.EmbyDataUpdateCoordinator.async_setup_websocket",
            new_callable=AsyncMock,
        ),
    ):
        setup_mock_emby_client(
            client_class.return_value, {"Id": "server-123", "ServerName": "Test"}
        )
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        try:
            await hass.async_block_till_done()
            yield
        finally:
            assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


class TestSendMessageService:
    """Test send_message service."""

    @pytest.mark.asyncio
    async def test_service_registered(
        self,
        hass: HomeAssistant,
        setup_emby: None,
    ) -> None:
        """Test send_message service is registered."""
        assert hass.services.has_service(DOMAIN, "send_message")


class TestMarkPlayedService:
    """Test mark_played service."""

    @pytest.mark.asyncio
    async def test_service_registered(
        self,
        hass: HomeAssistant,
        setup_emby: None,
    ) -> None:
        """Test mark_played service is registered."""
        assert hass.services.has_service(DOMAIN, "mark_played")


class TestMarkUnplayedService:
    """Test mark_unplayed service."""

    @pytest.mark.asyncio
    async def test_service_registered(
        self,
        hass: HomeAssistant,
        setup_emby: None,
    ) -> None:
        """Test mark_unplayed service is registered."""
        assert hass.services.has_service(DOMAIN, "mark_unplayed")


class TestFavoriteServices:
    """Test favorite management services."""

    @pytest.mark.asyncio
    async def test_add_favorite_registered(
        self,
        hass: HomeAssistant,
        setup_emby: None,
    ) -> None:
        """Test add_favorite service is registered."""
        assert hass.services.has_service(DOMAIN, "add_favorite")

    @pytest.mark.asyncio
    async def test_remove_favorite_registered(
        self,
        hass: HomeAssistant,
        setup_emby: None,
    ) -> None:
        """Test remove_favorite service is registered."""
        assert hass.services.has_service(DOMAIN, "remove_favorite")


class TestLibraryServices:
    """Test library management services."""

    @pytest.mark.asyncio
    async def test_refresh_library_registered(
        self,
        hass: HomeAssistant,
        setup_emby: None,
    ) -> None:
        """Test refresh_library service is registered."""
        assert hass.services.has_service(DOMAIN, "refresh_library")

    @pytest.mark.asyncio
    async def test_send_command_registered(
        self,
        hass: HomeAssistant,
        setup_emby: None,
    ) -> None:
        """Test send_command service is registered."""
        assert hass.services.has_service(DOMAIN, "send_command")


class TestAPIClientMethods:
    """Test API client has methods for services."""

    def test_mark_played_method_exists(self) -> None:
        """Test async_mark_played method exists on client."""
        from custom_components.embymedia.api import EmbyClient

        assert hasattr(EmbyClient, "async_mark_played")

    def test_mark_unplayed_method_exists(self) -> None:
        """Test async_mark_unplayed method exists on client."""
        from custom_components.embymedia.api import EmbyClient

        assert hasattr(EmbyClient, "async_mark_unplayed")

    def test_add_favorite_method_exists(self) -> None:
        """Test async_add_favorite method exists on client."""
        from custom_components.embymedia.api import EmbyClient

        assert hasattr(EmbyClient, "async_add_favorite")

    def test_remove_favorite_method_exists(self) -> None:
        """Test async_remove_favorite method exists on client."""
        from custom_components.embymedia.api import EmbyClient

        assert hasattr(EmbyClient, "async_remove_favorite")

    def test_refresh_library_method_exists(self) -> None:
        """Test async_refresh_library method exists on client."""
        from custom_components.embymedia.api import EmbyClient

        assert hasattr(EmbyClient, "async_refresh_library")

    def test_refresh_item_method_exists(self) -> None:
        """Test async_refresh_item method exists on client."""
        from custom_components.embymedia.api import EmbyClient

        assert hasattr(EmbyClient, "async_refresh_item")

    def test_send_message_method_exists(self) -> None:
        """Test async_send_message method exists on client."""
        from custom_components.embymedia.api import EmbyClient

        assert hasattr(EmbyClient, "async_send_message")
