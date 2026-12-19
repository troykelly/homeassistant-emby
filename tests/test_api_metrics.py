"""Tests for API call metrics (Issue #293).

These tests verify that:
- API metrics are tracked per endpoint
- Response times are recorded
- Error counts are tracked
- Metrics are exposed via diagnostics
- WebSocket metrics are tracked
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


class TestApiMetricsDataclass:
    """Test ApiMetrics dataclass structure."""

    def test_api_metrics_exists(self) -> None:
        """Test that ApiMetrics dataclass is defined."""
        from custom_components.embymedia.metrics import ApiMetrics

        assert ApiMetrics is not None

    def test_api_metrics_fields(self) -> None:
        """Test ApiMetrics has required fields."""
        from custom_components.embymedia.metrics import ApiMetrics

        metrics = ApiMetrics(endpoint="/Sessions")

        assert metrics.endpoint == "/Sessions"
        assert metrics.call_count == 0
        assert metrics.total_time_ms == 0.0
        assert metrics.error_count == 0
        assert metrics.last_call is None

    def test_api_metrics_avg_response_time_zero(self) -> None:
        """Test avg_response_time returns 0 when no calls."""
        from custom_components.embymedia.metrics import ApiMetrics

        metrics = ApiMetrics(endpoint="/Sessions")

        assert metrics.avg_response_time == 0.0

    def test_api_metrics_avg_response_time_calculation(self) -> None:
        """Test avg_response_time is calculated correctly."""
        from custom_components.embymedia.metrics import ApiMetrics

        metrics = ApiMetrics(
            endpoint="/Sessions",
            call_count=10,
            total_time_ms=1500.0,
        )

        assert metrics.avg_response_time == 150.0


class TestWebSocketStatsDataclass:
    """Test WebSocketStats dataclass structure."""

    def test_websocket_stats_exists(self) -> None:
        """Test that WebSocketStats dataclass is defined."""
        from custom_components.embymedia.metrics import WebSocketStats

        assert WebSocketStats is not None

    def test_websocket_stats_fields(self) -> None:
        """Test WebSocketStats has required fields."""
        from custom_components.embymedia.metrics import WebSocketStats

        stats = WebSocketStats()

        assert stats.messages_received == 0
        assert stats.reconnection_count == 0
        assert stats.error_count == 0
        assert stats.connected_since is None

    def test_websocket_stats_uptime_hours_when_not_connected(self) -> None:
        """Test uptime_hours returns 0 when not connected."""
        from custom_components.embymedia.metrics import WebSocketStats

        stats = WebSocketStats()

        assert stats.uptime_hours == 0.0

    def test_websocket_stats_uptime_hours_calculation(self) -> None:
        """Test uptime_hours is calculated correctly."""
        from custom_components.embymedia.metrics import WebSocketStats

        # Set connected_since to 2 hours ago
        connected_time = datetime.now().timestamp() - 7200  # 2 hours ago
        stats = WebSocketStats(connected_since=connected_time)

        # Allow some tolerance for test execution time
        assert 1.9 <= stats.uptime_hours <= 2.1

    def test_websocket_stats_to_dict(self) -> None:
        """Test WebSocketStats.to_dict() method."""
        from custom_components.embymedia.metrics import WebSocketStats

        stats = WebSocketStats(
            messages_received=100,
            reconnection_count=3,
            error_count=1,
        )

        result = stats.to_dict()

        assert result["messages_received"] == 100
        assert result["reconnection_count"] == 3
        assert result["error_count"] == 1
        assert "uptime_hours" in result


class TestCoordinatorStatsDataclass:
    """Test CoordinatorStats dataclass structure."""

    def test_coordinator_stats_exists(self) -> None:
        """Test that CoordinatorStats dataclass is defined."""
        from custom_components.embymedia.metrics import CoordinatorStats

        assert CoordinatorStats is not None

    def test_coordinator_stats_fields(self) -> None:
        """Test CoordinatorStats has required fields."""
        from custom_components.embymedia.metrics import CoordinatorStats

        stats = CoordinatorStats(name="session")

        assert stats.name == "session"
        assert stats.update_count == 0
        assert stats.failure_count == 0
        assert stats.total_duration_ms == 0.0

    def test_coordinator_stats_avg_duration_zero(self) -> None:
        """Test avg_duration_ms returns 0 when no updates."""
        from custom_components.embymedia.metrics import CoordinatorStats

        stats = CoordinatorStats(name="session")

        assert stats.avg_duration_ms == 0.0

    def test_coordinator_stats_avg_duration_calculation(self) -> None:
        """Test avg_duration_ms is calculated correctly."""
        from custom_components.embymedia.metrics import CoordinatorStats

        stats = CoordinatorStats(
            name="session",
            update_count=5,
            total_duration_ms=500.0,
        )

        assert stats.avg_duration_ms == 100.0


class TestMetricsCollector:
    """Test MetricsCollector class."""

    def test_metrics_collector_exists(self) -> None:
        """Test that MetricsCollector class is defined."""
        from custom_components.embymedia.metrics import MetricsCollector

        assert MetricsCollector is not None

    def test_record_api_call_new_endpoint(self) -> None:
        """Test recording API call for new endpoint."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_api_call("/Sessions", 150.0)

        metrics = collector.get_api_metrics("/Sessions")
        assert metrics is not None
        assert metrics.call_count == 1
        assert metrics.total_time_ms == 150.0
        assert metrics.error_count == 0
        assert metrics.last_call is not None

    def test_record_api_call_existing_endpoint(self) -> None:
        """Test recording multiple API calls for same endpoint."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_api_call("/Sessions", 100.0)
        collector.record_api_call("/Sessions", 200.0)

        metrics = collector.get_api_metrics("/Sessions")
        assert metrics is not None
        assert metrics.call_count == 2
        assert metrics.total_time_ms == 300.0
        assert metrics.avg_response_time == 150.0

    def test_record_api_call_with_error(self) -> None:
        """Test recording API call that resulted in error."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_api_call("/Sessions", 50.0, error=True)

        metrics = collector.get_api_metrics("/Sessions")
        assert metrics is not None
        assert metrics.call_count == 1
        assert metrics.error_count == 1

    def test_record_websocket_message(self) -> None:
        """Test recording WebSocket message."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_websocket_message("Sessions")
        collector.record_websocket_message("Sessions")
        collector.record_websocket_message("LibraryChanged")

        stats = collector.get_websocket_stats()
        assert stats.messages_received == 3

    def test_record_websocket_connect(self) -> None:
        """Test recording WebSocket connection."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_websocket_connect()

        stats = collector.get_websocket_stats()
        assert stats.connected_since is not None
        assert stats.uptime_hours >= 0

    def test_record_websocket_disconnect(self) -> None:
        """Test recording WebSocket disconnection."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_websocket_connect()
        collector.record_websocket_disconnect()

        stats = collector.get_websocket_stats()
        assert stats.connected_since is None

    def test_record_websocket_reconnect(self) -> None:
        """Test recording WebSocket reconnection increments count."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_websocket_reconnect()
        collector.record_websocket_reconnect()

        stats = collector.get_websocket_stats()
        assert stats.reconnection_count == 2

    def test_record_websocket_error(self) -> None:
        """Test recording WebSocket error increments count."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_websocket_error()

        stats = collector.get_websocket_stats()
        assert stats.error_count == 1

    def test_record_coordinator_update(self) -> None:
        """Test recording coordinator update."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_coordinator_update("session", 180.0)

        stats = collector.get_coordinator_stats("session")
        assert stats is not None
        assert stats.update_count == 1
        assert stats.total_duration_ms == 180.0
        assert stats.failure_count == 0

    def test_record_coordinator_failure(self) -> None:
        """Test recording coordinator update failure."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_coordinator_update("session", 180.0, success=False)

        stats = collector.get_coordinator_stats("session")
        assert stats is not None
        assert stats.update_count == 1
        assert stats.failure_count == 1

    def test_to_diagnostics(self) -> None:
        """Test converting metrics to diagnostics format."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_api_call("/Sessions", 100.0)
        collector.record_api_call("/System/Info", 50.0)
        collector.record_websocket_message("Sessions")
        collector.record_coordinator_update("session", 180.0)

        result = collector.to_diagnostics()

        assert "api_calls" in result
        assert "/Sessions" in result["api_calls"]
        assert "/System/Info" in result["api_calls"]

        assert "websocket" in result
        assert result["websocket"]["messages_received"] == 1

        assert "coordinators" in result
        assert "session" in result["coordinators"]

    def test_reset_api_metrics(self) -> None:
        """Test resetting API metrics."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_api_call("/Sessions", 100.0)
        collector.reset_api_metrics()

        metrics = collector.get_api_metrics("/Sessions")
        assert metrics is None


class TestDiagnosticsIncludesMetrics:
    """Test that diagnostics includes efficiency metrics."""

    @pytest.mark.asyncio
    async def test_diagnostics_includes_efficiency_metrics(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test that diagnostics output includes efficiency_metrics section."""

        from custom_components.embymedia.diagnostics import (
            async_get_config_entry_diagnostics,
        )
        from custom_components.embymedia.metrics import MetricsCollector

        # Create mock coordinator with metrics
        mock_coordinator = MagicMock()
        mock_coordinator.data = {}
        mock_coordinator.server_id = "test-server"
        mock_coordinator.server_name = "Test Server"
        mock_coordinator.websocket_enabled = True
        mock_coordinator.last_update_success = True
        mock_coordinator.update_interval = None
        mock_coordinator.websocket = None

        # Create mock client with browse cache and metrics
        mock_client = MagicMock()
        mock_client.browse_cache.get_stats.return_value = {"hits": 10, "misses": 2, "entries": 5}

        # Add metrics collector and synthetic lifecycle events to client
        metrics_collector = MetricsCollector()
        metrics_collector.record_api_call("/Sessions", 100.0)
        metrics_collector.record_websocket_connect()
        metrics_collector.record_websocket_message(
            'Sessions secret-user query=hidden payload="private"'
        )
        metrics_collector.record_websocket_disconnect()
        metrics_collector.record_coordinator_update("sessions", 12.0, success=True)
        metrics_collector.record_coordinator_update("sessions", 20.0, success=False)
        mock_client.metrics = metrics_collector

        mock_coordinator.client = mock_client

        # Create mock entry
        mock_entry = MagicMock()
        mock_entry.entry_id = "test-entry-id"
        mock_entry.data = {"host": "emby.local", "port": 8096}
        mock_entry.options = {}
        mock_entry.runtime_data = MagicMock()
        mock_entry.runtime_data.session_coordinator = mock_coordinator
        mock_entry.runtime_data.server_coordinator.data = {}
        mock_entry.runtime_data.server_coordinator.update_interval = None
        mock_entry.runtime_data.library_coordinator.update_interval = None

        result = await async_get_config_entry_diagnostics(hass, mock_entry)

        assert "efficiency_metrics" in result
        assert "api_calls" in result["efficiency_metrics"]
        assert result["efficiency_metrics"]["websocket"]["messages_received"] == 1
        assert result["efficiency_metrics"]["websocket"]["uptime_hours"] == 0
        assert result["efficiency_metrics"]["coordinators"]["updates"] == 2
        assert result["efficiency_metrics"]["coordinators"]["failures"] == 1
        assert "secret-user" not in str(result["efficiency_metrics"])
        assert "query=hidden" not in str(result["efficiency_metrics"])
        assert "private" not in str(result["efficiency_metrics"])


class TestApiClientInstrumentsMetrics:
    """Test that EmbyClient instruments API calls with metrics."""

    @pytest.mark.asyncio
    async def test_client_has_metrics_collector(self) -> None:
        """Test that EmbyClient has a metrics collector."""
        from custom_components.embymedia.api import EmbyClient

        client = EmbyClient(
            host="test.local",
            port=8096,
            api_key="test-key",
        )

        assert hasattr(client, "metrics")
        assert client.metrics is not None

    @pytest.mark.asyncio
    async def test_api_request_records_metrics(self) -> None:
        """Test that API requests are instrumented with metrics."""
        import aiohttp
        from aiohttp import ClientResponse

        from custom_components.embymedia.api import EmbyClient

        client = EmbyClient(
            host="test.local",
            port=8096,
            api_key="test-key",
        )

        # Mock the session and response
        mock_response = MagicMock(spec=ClientResponse)
        mock_response.status = 200
        mock_response.reason = "OK"
        mock_response.json = AsyncMock(return_value={})

        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.closed = False

        # Create a proper async context manager for the request
        mock_context_manager = MagicMock()
        mock_context_manager.__aenter__ = AsyncMock(return_value=mock_response)
        mock_context_manager.__aexit__ = AsyncMock(return_value=None)
        mock_session.request = MagicMock(return_value=mock_context_manager)

        client._session = mock_session
        client._owns_session = False

        # Make a request
        await client._request("GET", "/System/Info")

        # Check metrics were recorded
        metrics = client.metrics.get_api_metrics("/System/Info")
        assert metrics is not None
        assert metrics.call_count == 1
        assert metrics.total_time_ms > 0

        await client.close()

    @pytest.mark.asyncio
    async def test_api_request_records_error_metrics(self) -> None:
        """Test that API errors are recorded in metrics."""
        import aiohttp
        from aiohttp import ClientResponse

        from custom_components.embymedia.api import EmbyClient
        from custom_components.embymedia.exceptions import EmbyServerError

        client = EmbyClient(
            host="test.local",
            port=8096,
            api_key="test-key",
        )

        # Mock the session and response
        mock_response = MagicMock(spec=ClientResponse)
        mock_response.status = 500
        mock_response.reason = "Internal Server Error"

        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.closed = False

        mock_context_manager = MagicMock()
        mock_context_manager.__aenter__ = AsyncMock(return_value=mock_response)
        mock_context_manager.__aexit__ = AsyncMock(return_value=None)
        mock_session.request = MagicMock(return_value=mock_context_manager)

        client._session = mock_session
        client._owns_session = False

        # Make a request that fails
        with pytest.raises(EmbyServerError):
            await client._request("GET", "/Sessions")

        # Check error was recorded
        metrics = client.metrics.get_api_metrics("/Sessions")
        assert metrics is not None
        assert metrics.call_count == 1
        assert metrics.error_count == 1

        await client.close()


def _api_calls(diagnostics: dict[str, object]) -> dict[str, dict[str, float]]:
    """Narrow the exported api_calls section for typed assertions (issue #351)."""
    api_calls = diagnostics["api_calls"]
    assert isinstance(api_calls, dict)
    return api_calls


class TestMetricsRouteAggregation:
    """Issue #351: aggregate diagnostics by bounded route, not users or searches."""

    def test_thousand_searches_across_two_users_yield_one_bucket(self) -> None:
        """1,000 distinct searches over two users collapse into one route bucket."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        users = ["user-alpha-1111", "user-beta-2222"]
        for index in range(1000):
            user_id = users[index % 2]
            endpoint = f"/Users/{user_id}/Items?SearchTerm=zq{index}term&Limit=50&Recursive=true"
            collector.record_api_call(endpoint, 10.0)

        result = collector.to_diagnostics()
        api_calls = result["api_calls"]
        assert isinstance(api_calls, dict)
        assert len(api_calls) == 1
        (bucket,) = api_calls.values()
        assert isinstance(bucket, dict)
        assert bucket["count"] == 1000

    def test_exported_keys_contain_no_search_text_user_id_or_credential(self) -> None:
        """Exported metric keys never leak search text, user IDs, or API keys."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        secret_search = "super secret movie title"
        user_id = "9f8e7d6c5b4a39281706"
        api_key = "credential-XYZ-789"
        collector.record_api_call(
            f"/Users/{user_id}/Items?SearchTerm={secret_search}&api_key={api_key}",
            12.0,
        )
        collector.record_api_call("/System/Info", 5.0)

        exported = str(collector.to_diagnostics()["api_calls"])
        assert secret_search not in exported
        assert "super%20secret" not in exported
        assert user_id not in exported
        assert api_key not in exported
        assert "SearchTerm" not in exported

    def test_user_ids_and_item_ids_are_replaced_by_placeholders(self) -> None:
        """Dynamic path identifiers collapse into bounded template placeholders."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_api_call("/Users/abc123/PlayedItems/item-9/", 1.0)
        collector.record_api_call("/Users/def456/PlayedItems/item-7", 1.0)
        collector.record_api_call("/Sessions/sess-1/Playing/Stop", 1.0)
        collector.record_api_call("/Sessions/sess-2/Playing/Stop", 1.0)

        keys = set(_api_calls(collector.to_diagnostics()))
        assert keys == {"/Users/{id}/PlayedItems/{id}", "/Sessions/{id}/Playing/Stop"}

    def test_route_bucket_keeps_latency_and_error_totals(self) -> None:
        """Totals, latency averages and error counts stay useful per route."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_api_call("/Users/u1/Items?SearchTerm=a", 100.0)
        collector.record_api_call("/Users/u2/Items?SearchTerm=b", 300.0, error=True)

        bucket = _api_calls(collector.to_diagnostics())["/Users/{id}/Items"]
        assert bucket == {"count": 2, "avg_ms": 200.0, "errors": 1}

    def test_client_search_requests_share_one_bounded_bucket(self) -> None:
        """Through the real client, searches for two users share one route bucket."""
        import asyncio

        import aiohttp
        from aiohttp import ClientResponse

        from custom_components.embymedia.api import EmbyClient

        client = EmbyClient(host="test.local", port=8096, api_key="test-key-secret")
        mock_response = MagicMock(spec=ClientResponse)
        mock_response.status = 200
        mock_response.reason = "OK"
        mock_response.json = AsyncMock(return_value={"Items": []})
        mock_session = MagicMock(spec=aiohttp.ClientSession)
        mock_session.closed = False
        mock_context_manager = MagicMock()
        mock_context_manager.__aenter__ = AsyncMock(return_value=mock_response)
        mock_context_manager.__aexit__ = AsyncMock(return_value=None)
        mock_session.request = MagicMock(return_value=mock_context_manager)
        client._session = mock_session
        client._owns_session = False

        async def run() -> None:
            for index in range(1000):
                user_id = "user-alpha" if index % 2 == 0 else "user-beta"
                await client.async_search_items(user_id, f"term{index}")

        asyncio.run(run())

        exported = str(_api_calls(client.metrics.to_diagnostics()))
        assert "term" not in exported
        assert "user-alpha" not in exported
        assert "user-beta" not in exported
        assert "test-key-secret" not in exported
        assert "{id}" in exported
        route = client.metrics.get_api_metrics("/Users/{id}/Items")
        assert route is not None
        assert route.call_count == 1000
        asyncio.run(client.close())


class TestMetricsFailClosedRouteMasking:
    """Review finding on #391: unknown shapes must never export raw ids or names."""

    def test_unlisted_position_guid_is_masked(self) -> None:
        """A GUID-shaped segment in an unlisted position is masked, not exported."""
        from custom_components.embymedia.metrics import normalize_route

        result = normalize_route("/Foo/9f8e7d6c5b4a3928")
        assert "9f8e7d6c5b4a3928" not in result
        assert result == "/{id}/{id}"

    def test_session_id_before_fixed_words_is_masked(self) -> None:
        """A session ID is masked even though it sits between fixed words."""
        from custom_components.embymedia.metrics import normalize_route

        result = normalize_route("/Sessions/abc/Playing/Stop")
        assert "abc" not in result
        assert result == "/Sessions/{id}/Playing/Stop"

    def test_user_name_in_user_position_is_masked(self) -> None:
        """A user name (not a numeric id) in the user position is masked."""
        from custom_components.embymedia.metrics import normalize_route

        result = normalize_route("/Users/Alice/Items")
        assert "Alice" not in result
        assert result == "/Users/{id}/Items"

    def test_unknown_plain_word_is_masked_by_default(self) -> None:
        """Deny by default: an unknown non-fixed word is masked, not exported."""
        from custom_components.embymedia.metrics import normalize_route

        result = normalize_route("/Customer/Secretword")
        assert "Secretword" not in result
        assert result == "/{id}/{id}"

    def test_fixed_words_remain_unmasked(self) -> None:
        """Known Emby route words are kept so the route stays useful."""
        from custom_components.embymedia.metrics import normalize_route

        assert normalize_route("/Items/Counts") == "/Items/Counts"
        assert normalize_route("/System/Info") == "/System/Info"
        assert normalize_route("/Sessions/s1/Playing/Stop") == "/Sessions/{id}/Playing/Stop"

    def test_exported_keys_never_contain_reviewer_examples(self) -> None:
        """Exported keys for the reviewer's inputs contain no raw id or name."""
        from custom_components.embymedia.metrics import MetricsCollector

        collector = MetricsCollector()
        collector.record_api_call("/Foo/9f8e7d6c5b4a3928", 1.0)
        collector.record_api_call("/Sessions/abc/Playing/Stop", 1.0)
        collector.record_api_call("/Users/Alice/Items", 1.0)

        exported = str(collector.to_diagnostics()["api_calls"])
        for raw in ("9f8e7d6c5b4a3928", "abc", "Alice"):
            assert raw not in exported
