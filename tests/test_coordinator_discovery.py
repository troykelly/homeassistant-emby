"""Tests for EmbyDiscoveryCoordinator."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import timedelta
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.embymedia.const import (
    DEFAULT_DISCOVERY_SCAN_INTERVAL,
    DISCOVERY_CACHE_TTL,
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
    client.async_get_user_item_count = AsyncMock(return_value=0)
    client.async_get_playlist_count = AsyncMock(return_value=0)
    return client


@pytest.fixture
def mock_config_entry() -> MagicMock:
    """Create a mock config entry."""
    entry = MagicMock()
    entry.options = {}
    return entry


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
        for method in (
            mock_client.async_get_next_up,
            mock_client.async_get_resumable_items,
            mock_client.async_get_latest_media,
            mock_client.async_get_suggestions,
            mock_client.async_get_user_item_count,
            mock_client.async_get_playlist_count,
        ):
            method.side_effect = EmbyConnectionError("Connection failed")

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

        async def slow_count(*args: object, **kwargs: object) -> int:
            await asyncio.sleep(delay_seconds)
            return 0

        mock_client = MagicMock()
        mock_client.async_get_next_up = AsyncMock(side_effect=slow_api_call)
        mock_client.async_get_resumable_items = AsyncMock(side_effect=slow_api_call)
        mock_client.async_get_latest_media = AsyncMock(side_effect=slow_api_call)
        mock_client.async_get_suggestions = AsyncMock(side_effect=slow_api_call)
        mock_client.async_get_user_item_count = AsyncMock(side_effect=slow_count)
        mock_client.async_get_playlist_count = AsyncMock(side_effect=slow_count)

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
        assert mock_client.async_get_user_item_count.await_count == 3
        mock_client.async_get_playlist_count.assert_awaited_once_with(user_id="user456")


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
        mock_client.async_get_user_item_count = AsyncMock(
            side_effect=EmbyServerError("Server error: 500 Internal Server Error")
        )
        mock_client.async_get_playlist_count = AsyncMock(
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
        for method in (
            mock_client.async_get_next_up,
            mock_client.async_get_resumable_items,
            mock_client.async_get_latest_media,
            mock_client.async_get_suggestions,
            mock_client.async_get_user_item_count,
            mock_client.async_get_playlist_count,
        ):
            method.side_effect = EmbyConnectionError("Connection failed")

        coordinator = EmbyDiscoveryCoordinator(
            hass=hass,
            client=mock_client,
            server_id="server123",
            config_entry=mock_config_entry,
            user_id="user456",
        )

        with pytest.raises(UpdateFailed):
            await coordinator._async_update_data()


@pytest.mark.parametrize("error", [EmbyServerError, EmbyConnectionError])
async def test_successful_sections_expire_independently_of_failed_section(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MagicMock,
    error: type[Exception],
) -> None:
    """Retry one failed family while preserving the original TTL on siblings."""
    coordinator = EmbyDiscoveryCoordinator(
        hass, mock_client, "server", mock_config_entry, "test-user"
    )
    healthy = mock_client.async_get_next_up
    healthy.side_effect = [[{"Id": "original"}], [{"Id": "after-expiry"}], [{"Id": "after-event"}]]
    failing = mock_client.async_get_suggestions
    failing.side_effect = [error("section down"), error("still down"), [{"Id": "recovered"}], []]

    with patch("custom_components.embymedia.cache.time.time", return_value=1000) as clock:
        await coordinator.async_refresh()
        assert coordinator.last_update_success
        assert coordinator.data["next_up"][0]["Id"] == "original"
        assert coordinator.data["suggestions"] == []

        clock.return_value += DISCOVERY_CACHE_TTL - 1
        await coordinator.async_refresh()
        # At this point the only network request failed. Cached siblings are
        # useful but cannot establish connectivity.
        assert coordinator.last_update_success is (error is EmbyServerError)
        assert coordinator.data["next_up"][0]["Id"] == "original"
        assert (healthy.await_count, failing.await_count) == (1, 2)
        assert coordinator.get_cache_stats()["entries"] == 7

        clock.return_value += 2
        await coordinator.async_refresh()
        assert coordinator.last_update_success
        assert coordinator.data["next_up"][0]["Id"] == "after-expiry"
        assert coordinator.data["suggestions"][0]["Id"] == "recovered"

        coordinator.on_library_changed()
        await coordinator.async_refresh()
        assert coordinator.data["next_up"][0]["Id"] == "after-event"
        assert (healthy.await_count, failing.await_count) == (3, 4)


async def test_discovery_recovers_by_retrying_only_failed_transport_request(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """Reuse still-fresh sections when the only failed request recovers."""
    coordinator = EmbyDiscoveryCoordinator(
        hass, mock_client, "server", mock_config_entry, "test-user"
    )
    mock_client.async_get_suggestions.side_effect = [
        EmbyConnectionError("suggestions unreachable"),
        EmbyConnectionError("transport unavailable"),
        EmbyConnectionError("transport still unavailable"),
        [{"Id": "recovered"}],
    ]

    await coordinator.async_refresh()
    # Other requests succeeded in this poll, so the first snapshot is usable.
    assert coordinator.last_update_success
    for _ in range(2):
        await coordinator.async_refresh()
        assert not coordinator.last_update_success

    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert coordinator.data["suggestions"][0]["Id"] == "recovered"
    assert mock_client.async_get_suggestions.await_count == 4
    mock_client.async_get_next_up.assert_awaited_once()
    assert mock_client.async_get_user_item_count.await_count == 3


@pytest.mark.parametrize("error", [EmbyServerError, EmbyConnectionError])
async def test_discovery_partial_error_log_omits_user_and_error_details(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MagicMock,
    caplog: pytest.LogCaptureFixture,
    error: type[Exception],
) -> None:
    """Partial error logs never include a user's name, identifier, or error text."""
    coordinator = EmbyDiscoveryCoordinator(
        hass,
        mock_client,
        "server",
        mock_config_entry,
        "private-user-id",
        user_name="private-user-name",
    )
    mock_client.async_get_suggestions.side_effect = error("private-error-content")
    with caplog.at_level("DEBUG", logger="custom_components.embymedia.coordinator_discovery"):
        await coordinator._async_update_data()
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "custom_components.embymedia.coordinator_discovery"
        and (
            "request failed" in record.getMessage() or "section unavailable" in record.getMessage()
        )
    ]
    assert messages
    for message in messages:
        assert "private-user-id" not in message
        assert "private-user-name" not in message
        assert "private-error-content" not in message


async def test_discovery_retries_only_the_failed_count(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """Count failures must not discard or refetch their successful siblings."""
    calls: Counter[str] = Counter()

    async def count(*, user_id: str, filters: str) -> int:
        calls[filters] += 1
        if filters == "IsFavorite" and calls[filters] == 1:
            raise EmbyServerError("count failed")
        return 4

    mock_client.async_get_user_item_count = AsyncMock(side_effect=count)
    mock_client.async_get_playlist_count = AsyncMock(return_value=1)
    coordinator = EmbyDiscoveryCoordinator(
        hass, mock_client, "server", mock_config_entry, "test-user"
    )
    first = await coordinator._async_update_data()
    assert first["user_counts"] == {
        "favorites_count": 0,
        "played_count": 4,
        "resumable_count": 4,
        "playlist_count": 1,
    }
    second = await coordinator._async_update_data()
    assert second["user_counts"]["favorites_count"] == 4
    assert calls == {"IsFavorite": 2, "IsPlayed": 1, "IsResumable": 1}
    mock_client.async_get_playlist_count.assert_awaited_once()


async def test_discovery_budget_covers_all_users_and_count_requests(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """Many recurring refreshes cannot multiply the entry's leaf request fanout."""
    active = peak = 0
    calls: Counter[str] = Counter()

    async def record(user_id: str) -> None:
        nonlocal peak, active
        calls[user_id] += 1
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0)
        finally:
            active -= 1

    async def count(user_id: str, filters: str = "") -> int:
        await record(user_id)
        return 1

    async def items(user_id: str) -> list[object]:
        await record(user_id)
        return []

    for method in (
        mock_client.async_get_next_up,
        mock_client.async_get_resumable_items,
        mock_client.async_get_latest_media,
        mock_client.async_get_suggestions,
    ):
        method.side_effect = items
    mock_client.async_get_user_item_count = AsyncMock(side_effect=count)
    mock_client.async_get_playlist_count = AsyncMock(side_effect=count)

    users = [f"user-{index}" for index in range(12)]
    slots = asyncio.Semaphore(8)
    coordinators = [
        EmbyDiscoveryCoordinator(
            hass, mock_client, "server", mock_config_entry, user, request_slots=slots
        )
        for user in users
    ]
    await asyncio.gather(*(coordinator.async_refresh() for coordinator in coordinators))
    assert calls == dict.fromkeys(users, 8)
    assert peak == 8
    for coordinator in coordinators:
        coordinator.on_library_changed()
    await asyncio.gather(*(coordinator.async_refresh() for coordinator in coordinators))
    assert calls == dict.fromkeys(users, 16)
    assert peak == 8


async def test_discovery_budget_isolated_and_released_on_cancel(
    hass: HomeAssistant, mock_client: MagicMock, mock_config_entry: MagicMock
) -> None:
    """Cancel both queued and active leaf requests; another entry is independent."""
    slots = asyncio.Semaphore(1)
    started = asyncio.Event()
    finished = asyncio.Event()
    release = asyncio.Event()

    async def items(user_id: str) -> list[object]:
        if user_id == "blocked":
            started.set()
            try:
                await release.wait()
            finally:
                finished.set()
        return []

    mock_client.async_get_next_up.side_effect = items
    blocked = EmbyDiscoveryCoordinator(
        hass, mock_client, "server", mock_config_entry, "blocked", request_slots=slots
    )
    other = EmbyDiscoveryCoordinator(hass, mock_client, "server", MagicMock(), "independent")
    task = asyncio.create_task(blocked.async_refresh())
    try:
        await asyncio.wait_for(started.wait(), 2)
        await asyncio.wait_for(other.async_refresh(), 2)
        assert other.last_update_success
        assert mock_client.async_get_playlist_count.await_count == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
        assert finished.is_set()
        assert not slots.locked()
        assert blocked.get_cache_stats()["entries"] == 0
        assert mock_client.async_get_playlist_count.await_count == 1
        release.set()
        await asyncio.wait_for(blocked.async_refresh(), 2)
        assert blocked.last_update_success
        assert blocked.get_cache_stats()["entries"] == 8
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
