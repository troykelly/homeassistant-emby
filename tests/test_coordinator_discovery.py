"""Tests for EmbyDiscoveryCoordinator."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.http.auth import SIGN_QUERY_PARAM
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.embymedia.const import (
    DEFAULT_DISCOVERY_SCAN_INTERVAL,
    DOMAIN,
)
from custom_components.embymedia.coordinator_discovery import (
    EmbyDiscoveryCoordinator,
    EmbyDiscoveryData,
)
from custom_components.embymedia.exceptions import EmbyConnectionError, EmbyError, EmbyServerError

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


@pytest.fixture
def mock_client() -> MagicMock:
    """Create a mock EmbyClient."""
    client = MagicMock()
    client.async_get_next_up = AsyncMock(return_value=[])
    client.async_get_resumable_items = AsyncMock(return_value=[])
    client.async_get_latest_media = AsyncMock(return_value=[])
    client.async_get_suggestions = AsyncMock(return_value=[])
    # Batch user counts method (#291)
    client.async_get_all_user_counts = AsyncMock(
        return_value={
            "favorites_count": 0,
            "played_count": 0,
            "resumable_count": 0,
            "playlist_count": 0,
        }
    )
    return client


@pytest.fixture
def _seed_content_token(hass: HomeAssistant) -> None:
    """Seed the HA content-user refresh token required to sign image paths."""
    hass.data["http.auth"] = "content-refresh-token-id"


@pytest.fixture
def mock_config_entry() -> MagicMock:
    """Create a mock config entry."""
    entry = MagicMock()
    entry.options = {}
    return entry


class TestEmbyDiscoveryCoordinatorImageUrl:
    """Test signed image URLs exposed by discovery coordinators."""

    async def test_get_image_url_returns_signed_proxy_path(
        self,
        hass: HomeAssistant,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
        _seed_content_token: None,
    ) -> None:
        """Image-capable discovery coordinators provide signed proxy paths."""
        from urllib.parse import parse_qs, urlsplit

        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
        )

        url = coordinator.get_image_url(
            "item-789", image_type="Backdrop", max_width=1280, max_height=720, tag="abc"
        )

        parsed = urlsplit(url)
        assert parsed.path == "/api/embymedia/image/server123/item-789/Backdrop"
        query = parse_qs(parsed.query)
        assert query["maxWidth"] == ["1280"]
        assert query["maxHeight"] == ["720"]
        assert query["tag"] == ["abc"]
        assert SIGN_QUERY_PARAM in query
        assert "api_key" not in query


class TestEmbyDiscoveryCoordinatorInit:
    """Test EmbyDiscoveryCoordinator initialization."""

    async def test_coordinator_initialization(
        self,
        hass: HomeAssistant,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Test coordinator initializes with correct parameters."""
        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
        )

        assert coordinator.client == mock_client
        assert coordinator.server_id == "server123"
        assert coordinator.user_id == "user456"
        assert coordinator.user_name == "user456"  # Defaults to user_id when not provided
        assert coordinator.update_interval == timedelta(seconds=DEFAULT_DISCOVERY_SCAN_INTERVAL)
        assert coordinator.name == f"{DOMAIN}_server123_discovery_user456"

    async def test_coordinator_custom_scan_interval(
        self,
        hass: HomeAssistant,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Test coordinator uses custom scan interval."""
        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
            scan_interval=600,
        )

        assert coordinator.update_interval == timedelta(seconds=600)


class TestEmbyDiscoveryCoordinatorUpdate:
    """Test EmbyDiscoveryCoordinator data updates."""

    async def test_async_update_data_fetches_all_data(
        self,
        hass: HomeAssistant,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Test async_update_data fetches all discovery data."""
        mock_client.async_get_next_up = AsyncMock(
            return_value=[
                {
                    "Id": "episode1",
                    "Name": "Next Episode",
                    "Type": "Episode",
                    "SeriesName": "Test Series",
                }
            ]
        )
        mock_client.async_get_resumable_items = AsyncMock(
            return_value=[
                {
                    "Id": "movie1",
                    "Name": "Paused Movie",
                    "Type": "Movie",
                    "UserData": {"PlayedPercentage": 50.0},
                }
            ]
        )
        mock_client.async_get_latest_media = AsyncMock(
            return_value=[
                {
                    "Id": "new1",
                    "Name": "New Movie",
                    "Type": "Movie",
                    "DateCreated": "2024-01-15T10:00:00Z",
                }
            ]
        )
        mock_client.async_get_suggestions = AsyncMock(
            return_value=[
                {
                    "Id": "suggest1",
                    "Name": "Suggested Movie",
                    "Type": "Movie",
                }
            ]
        )

        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
        )

        data = await coordinator._async_update_data()

        # Verify all API calls were made with correct user_id
        mock_client.async_get_next_up.assert_called_once_with(user_id="user456")
        mock_client.async_get_resumable_items.assert_called_once_with(user_id="user456")
        mock_client.async_get_latest_media.assert_called_once_with(user_id="user456")
        mock_client.async_get_suggestions.assert_called_once_with(user_id="user456")

        # Verify data structure
        assert len(data["next_up"]) == 1
        assert data["next_up"][0]["Id"] == "episode1"
        assert len(data["continue_watching"]) == 1
        assert data["continue_watching"][0]["Id"] == "movie1"
        assert len(data["recently_added"]) == 1
        assert data["recently_added"][0]["Id"] == "new1"
        assert len(data["suggestions"]) == 1
        assert data["suggestions"][0]["Id"] == "suggest1"

    async def test_async_update_data_handles_empty_responses(
        self,
        hass: HomeAssistant,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Test async_update_data handles empty responses."""
        mock_client.async_get_next_up = AsyncMock(return_value=[])
        mock_client.async_get_resumable_items = AsyncMock(return_value=[])
        mock_client.async_get_latest_media = AsyncMock(return_value=[])
        mock_client.async_get_suggestions = AsyncMock(return_value=[])

        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
        )

        data = await coordinator._async_update_data()

        assert data["next_up"] == []
        assert data["continue_watching"] == []
        assert data["recently_added"] == []
        assert data["suggestions"] == []

    async def test_async_update_data_connection_error(
        self,
        hass: HomeAssistant,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Test async_update_data raises UpdateFailed on connection error."""
        mock_client.async_get_next_up = AsyncMock(
            side_effect=EmbyConnectionError("Connection failed")
        )

        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
        )

        with pytest.raises(UpdateFailed) as exc_info:
            await coordinator._async_update_data()

        assert "Failed to connect" in str(exc_info.value)

    async def test_async_update_data_generic_error(
        self,
        hass: HomeAssistant,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Test async_update_data raises UpdateFailed on generic error."""
        mock_client.async_get_next_up = AsyncMock(side_effect=EmbyError("Something went wrong"))

        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
        )

        with pytest.raises(UpdateFailed) as exc_info:
            await coordinator._async_update_data()

        assert "Error fetching discovery data" in str(exc_info.value)


class TestEmbyDiscoveryDataTypedDict:
    """Test EmbyDiscoveryData TypedDict structure."""

    def test_discovery_data_structure(self) -> None:
        """Test EmbyDiscoveryData has correct structure."""
        data: EmbyDiscoveryData = {
            "next_up": [],
            "continue_watching": [],
            "recently_added": [],
            "suggestions": [],
            "user_counts": {
                "favorites_count": 0,
                "played_count": 0,
                "resumable_count": 0,
                "playlist_count": 0,
            },
        }
        assert "next_up" in data
        assert "continue_watching" in data
        assert "recently_added" in data
        assert "suggestions" in data
        assert "user_counts" in data


class TestEmbyDiscoveryCoordinatorParallelExecution:
    """Test that coordinator uses asyncio.gather for parallel API calls."""

    async def test_parallel_api_calls_faster_than_sequential(
        self,
        hass: HomeAssistant,
        mock_config_entry: MagicMock,
    ) -> None:
        """Test that API calls run in parallel, not sequentially.

        If 5 calls with 50ms delay each ran sequentially, it would take 250ms.
        In parallel, they should complete in ~50ms (plus overhead).
        We assert completion in under 150ms to prove parallelism.

        Note: With batch user counts (#291), we now make 5 calls instead of 8:
        - async_get_next_up
        - async_get_resumable_items
        - async_get_latest_media
        - async_get_suggestions
        - async_get_all_user_counts (which internally runs 4 calls in parallel)
        """
        import asyncio
        import time

        delay_seconds = 0.05  # 50ms per call

        async def slow_api_call(*args: object, **kwargs: object) -> list[object]:
            """Simulate a slow API call."""
            await asyncio.sleep(delay_seconds)
            return []

        async def slow_batch_counts(*args: object, **kwargs: object) -> dict[str, int]:
            """Simulate a slow batch counts API call."""
            await asyncio.sleep(delay_seconds)
            return {
                "favorites_count": 0,
                "played_count": 0,
                "resumable_count": 0,
                "playlist_count": 0,
            }

        mock_client = MagicMock()
        mock_client.async_get_next_up = AsyncMock(side_effect=slow_api_call)
        mock_client.async_get_resumable_items = AsyncMock(side_effect=slow_api_call)
        mock_client.async_get_latest_media = AsyncMock(side_effect=slow_api_call)
        mock_client.async_get_suggestions = AsyncMock(side_effect=slow_api_call)
        mock_client.async_get_all_user_counts = AsyncMock(side_effect=slow_batch_counts)

        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
        )

        # Measure execution time
        start = time.time()
        await coordinator._async_update_data()
        elapsed = time.time() - start

        # 5 calls at 50ms each:
        # Sequential: 250ms minimum (5 * 50ms)
        # Parallel: ~50ms (plus overhead)
        # We allow up to 150ms to account for overhead but prove parallelism
        assert elapsed < 0.15, (
            f"API calls took {elapsed:.3f}s - "
            f"should be < 0.15s if running in parallel (5 calls * 50ms sequential = 250ms)"
        )

    async def test_all_api_methods_called(
        self,
        hass: HomeAssistant,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Test that all 5 API calls are made during update.

        With batch user counts (#291), we now make 5 calls:
        - async_get_next_up
        - async_get_resumable_items
        - async_get_latest_media
        - async_get_suggestions
        - async_get_all_user_counts (consolidates 4 previous separate calls)
        """
        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
        )

        await coordinator._async_update_data()

        # Verify all 5 API calls were made
        mock_client.async_get_next_up.assert_called_once_with(user_id="user456")
        mock_client.async_get_resumable_items.assert_called_once_with(user_id="user456")
        mock_client.async_get_latest_media.assert_called_once_with(user_id="user456")
        mock_client.async_get_suggestions.assert_called_once_with(user_id="user456")
        # Batch user counts replaces 4 individual calls (#291)
        mock_client.async_get_all_user_counts.assert_called_once_with(user_id="user456")


class TestEmbyDiscoveryCoordinatorPartialFailure:
    """Test a server error on one discovery section does not fail the whole refresh (#332).

    On Emby 4.9.x servers some discovery endpoints (e.g. Suggestions and the
    IsFavorite/IsPlayed/IsResumable item-count queries) return HTTP 500 while
    others succeed. A single failing section must not make the whole entry
    fail its first refresh and retry setup forever.
    """

    async def test_server_error_on_one_section_keeps_other_sections(
        self,
        hass: HomeAssistant,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A 500 from suggestions returns the other sections instead of raising."""
        mock_client.async_get_next_up = AsyncMock(
            return_value=[{"Id": "episode1", "Name": "Next", "Type": "Episode"}]
        )
        mock_client.async_get_suggestions = AsyncMock(
            side_effect=EmbyServerError("Server error: 500 Internal Server Error")
        )

        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
        )

        data = await coordinator._async_update_data()

        assert data["suggestions"] == []
        assert len(data["next_up"]) == 1
        assert data["next_up"][0]["Id"] == "episode1"

    async def test_server_error_on_user_counts_defaults_counts(
        self,
        hass: HomeAssistant,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A 500 from the user counts batch defaults counts to zero instead of raising."""
        mock_client.async_get_all_user_counts = AsyncMock(
            side_effect=EmbyServerError("Server error: 500 Internal Server Error")
        )

        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
        )

        data = await coordinator._async_update_data()

        assert data["user_counts"] == {
            "favorites_count": 0,
            "played_count": 0,
            "resumable_count": 0,
            "playlist_count": 0,
        }

    async def test_first_refresh_succeeds_when_discovery_section_returns_500(
        self,
        hass: HomeAssistant,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """Setup-style refresh marks the coordinator successful (no ConfigEntryNotReady)."""
        mock_client.async_get_resumable_items = AsyncMock(
            side_effect=EmbyServerError("Server error: 500 Internal Server Error")
        )

        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
        )

        await coordinator.async_refresh()

        assert coordinator.last_update_success is True
        assert coordinator.data is not None
        assert coordinator.data["continue_watching"] == []

    async def test_partial_result_is_not_cached(
        self,
        hass: HomeAssistant,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A partial result is not cached, so the failed section is retried next poll."""
        mock_client.async_get_suggestions = AsyncMock(
            side_effect=EmbyServerError("Server error: 500 Internal Server Error")
        )

        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
        )

        await coordinator._async_update_data()
        await coordinator._async_update_data()

        assert mock_client.async_get_suggestions.await_count == 2

    async def test_connection_error_still_fails_refresh(
        self,
        hass: HomeAssistant,
        mock_client: MagicMock,
        mock_config_entry: MagicMock,
    ) -> None:
        """A connection failure is still fatal so setup retries when the server is down."""
        mock_client.async_get_next_up = AsyncMock(
            side_effect=EmbyConnectionError("Connection failed")
        )

        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
        )

        with pytest.raises(UpdateFailed):
            await coordinator._async_update_data()
