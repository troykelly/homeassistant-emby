"""Tests for counting media collections without materialising item lists (#367).

Acceptance (1): a 10,001-item server yields the exact count while no response
carries more than COUNT_PAGE_SIZE rows. The fake server honours Limit, caps
every response at COUNT_PAGE_SIZE rows, and records the largest row count and
serialised byte size it returned.

Acceptance (2): empty, restricted (user scoped), truncated, missing
TotalRecordCount and legacy incorrect-count cases each produce a defined
result, and a disabled count consumer issues no count request.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.coordinator_discovery import EmbyDiscoveryCoordinator
from custom_components.embymedia.families import DiscoveryFamily

TOTAL_ITEMS = 10_001
# Largest serialised response the fixture allows: a page of COUNT_PAGE_SIZE rows
# with a small Id each (<= 64 bytes/row plus envelope). Byte bound for #367.
MAX_BYTES_PER_RESPONSE = 100 * 64 + 256
# Fixture contract (#367): the page size a response may carry and the fallback
# page cap. Both are defined here so the tests do not import new api symbols.
COUNT_PAGE_SIZE = 100
COUNT_FALLBACK_MAX_PAGES = 200


class FakeEmbyItemsServer:
    """Serve GET /Users/{id}/Items and /LiveTv/Recordings for a synthetic list.

    Every response carries at most COUNT_PAGE_SIZE rows. The server records
    the largest row count and serialised byte size of any response.
    """

    def __init__(
        self,
        total: int,
        *,
        report_total: bool = True,
        reported_total: int | None = None,
    ) -> None:
        self.total = total
        self.report_total = report_total
        self.reported_total = reported_total
        self.endpoints: list[str] = []
        self.queries: list[dict[str, list[str]]] = []
        self.max_rows = 0
        self.max_bytes = 0

    async def request(
        self, method: str, endpoint: str, include_auth: bool = True
    ) -> dict[str, object]:
        """Answer one GET the way a paging Emby server would."""
        assert method == "GET"
        self.endpoints.append(endpoint)
        query = parse_qs(urlsplit(endpoint).query)
        self.queries.append(query)
        start = int(query.get("StartIndex", ["0"])[0])
        requested = int(query["Limit"][0]) if "Limit" in query else COUNT_PAGE_SIZE
        limit = min(requested, COUNT_PAGE_SIZE)
        page_end = min(start + limit, self.total)
        rows: list[dict[str, str]] = [{"Id": f"item-{i}"} for i in range(start, page_end)]
        response: dict[str, object] = {"Items": rows, "StartIndex": start}
        if self.report_total:
            response["TotalRecordCount"] = (
                self.reported_total if self.reported_total is not None else self.total
            )
        self.max_rows = max(self.max_rows, len(rows))
        self.max_bytes = max(self.max_bytes, len(json.dumps(response)))
        return response


def _client_for(server: FakeEmbyItemsServer) -> EmbyClient:
    client = EmbyClient(host="emby.local", port=8096, api_key="test-key")
    client._request = server.request  # type: ignore[method-assign]
    return client


class TestTenThousandItemFixture:
    """Acceptance (1): exact count at 10,001 items, bounded response size."""

    @pytest.mark.asyncio
    async def test_playlist_count_exact_and_bounded(self) -> None:
        server = FakeEmbyItemsServer(TOTAL_ITEMS)
        client = _client_for(server)

        assert await client.async_get_playlist_count(user_id="user-123") == TOTAL_ITEMS
        assert server.max_rows <= COUNT_PAGE_SIZE
        assert server.max_bytes <= MAX_BYTES_PER_RESPONSE
        assert len(server.endpoints) == 1
        assert server.queries[0]["Limit"] == ["0"]
        assert server.queries[0]["IncludeItemTypes"] == ["Playlist"]

    @pytest.mark.asyncio
    async def test_collection_count_exact_and_bounded(self) -> None:
        server = FakeEmbyItemsServer(TOTAL_ITEMS)
        client = _client_for(server)

        assert await client.async_get_collection_count(user_id="user-123") == TOTAL_ITEMS
        assert server.max_rows <= COUNT_PAGE_SIZE
        assert len(server.endpoints) == 1
        assert server.queries[0]["Limit"] == ["0"]
        assert server.queries[0]["IncludeItemTypes"] == ["BoxSet"]

    @pytest.mark.asyncio
    async def test_recording_count_exact_and_bounded(self) -> None:
        server = FakeEmbyItemsServer(TOTAL_ITEMS)
        client = _client_for(server)

        assert await client.async_get_recording_count(user_id="user-123") == TOTAL_ITEMS
        assert server.max_rows <= COUNT_PAGE_SIZE
        assert len(server.endpoints) == 1
        assert server.queries[0]["Limit"] == ["0"]
        assert server.queries[0]["UserId"] == ["user-123"]

    @pytest.mark.asyncio
    async def test_user_counts_playlist_path_uses_total_not_list(self) -> None:
        server = FakeEmbyItemsServer(TOTAL_ITEMS)
        client = _client_for(server)

        with patch.object(client, "async_get_user_item_count", new=AsyncMock(return_value=0)):
            result = await client.async_get_all_user_counts(user_id="user-123")

        assert result["playlist_count"] == TOTAL_ITEMS
        assert server.max_rows <= COUNT_PAGE_SIZE


class TestCountDefinedCases:
    """Acceptance (2): empty, restricted, truncated, missing and legacy totals."""

    @pytest.mark.asyncio
    async def test_empty_collection_returns_zero(self) -> None:
        server = FakeEmbyItemsServer(0)
        client = _client_for(server)

        assert await client.async_get_playlist_count(user_id="user-123") == 0
        assert len(server.endpoints) == 1

    @pytest.mark.asyncio
    async def test_restricted_user_scope_stays_in_path(self) -> None:
        """User scoping (#340/#401): the count is requested under the user's path."""
        server = FakeEmbyItemsServer(7)
        client = _client_for(server)

        assert await client.async_get_collection_count(user_id="restricted-user") == 7
        assert server.endpoints[0].startswith("/Users/restricted-user/Items?")

    @pytest.mark.asyncio
    async def test_reported_total_is_authoritative_single_request(self) -> None:
        """A reported TotalRecordCount is trusted; no paging is performed."""
        server = FakeEmbyItemsServer(TOTAL_ITEMS)
        client = _client_for(server)

        assert await client.async_get_playlist_count(user_id="user-123") == TOTAL_ITEMS
        assert len(server.endpoints) == 1

    @pytest.mark.asyncio
    async def test_missing_total_pages_minimal_projection(self) -> None:
        server = FakeEmbyItemsServer(250, report_total=False)
        client = _client_for(server)

        assert await client.async_get_playlist_count(user_id="user-123") == 250
        assert server.max_rows <= COUNT_PAGE_SIZE
        # Count-only request, then fallback pages of 100, 100, 50 (short page ends).
        fallback = server.queries[1:]
        assert len(fallback) == 3
        assert all(q["Fields"] == ["Id"] for q in fallback)
        assert all(q["Limit"] == [str(COUNT_PAGE_SIZE)] for q in fallback)

    @pytest.mark.asyncio
    async def test_missing_total_10001_items_exact_and_bounded(self) -> None:
        server = FakeEmbyItemsServer(TOTAL_ITEMS, report_total=False)
        client = _client_for(server)

        assert await client.async_get_playlist_count(user_id="user-123") == TOTAL_ITEMS
        assert server.max_rows <= COUNT_PAGE_SIZE

    @pytest.mark.asyncio
    async def test_missing_total_on_empty_collection_returns_zero(self) -> None:
        server = FakeEmbyItemsServer(0, report_total=False)
        client = _client_for(server)

        assert await client.async_get_playlist_count(user_id="user-123") == 0

    @pytest.mark.asyncio
    async def test_legacy_incorrect_total_returned_as_reported(self) -> None:
        """Legacy under-reporting: the reported total (3) is the defined result.

        The count-only path does not read rows, so an under-reported total is
        returned as reported and no paging is attempted. Residual risk, documented.
        """
        server = FakeEmbyItemsServer(250, reported_total=3)
        client = _client_for(server)

        assert await client.async_get_playlist_count(user_id="user-123") == 3
        assert len(server.endpoints) == 1

    @pytest.mark.asyncio
    async def test_truncated_fallback_stops_at_page_cap(self) -> None:
        """A server with no total and endless full pages stops at the page cap."""
        server = FakeEmbyItemsServer(TOTAL_ITEMS * 10, report_total=False)
        client = _client_for(server)

        count = await client.async_get_playlist_count(user_id="user-123")

        assert count == COUNT_PAGE_SIZE * COUNT_FALLBACK_MAX_PAGES
        assert len(server.endpoints) == 1 + COUNT_FALLBACK_MAX_PAGES
        assert server.max_rows <= COUNT_PAGE_SIZE


class TestDisabledCountConsumerIssuesNoRequest:
    """Acceptance (2): a disabled count consumer issues no count request."""

    @pytest.mark.asyncio
    async def test_user_counts_family_disabled_skips_playlist_count(self) -> None:
        """Playlist count feeds only the USER_COUNTS family (#366). Disabled means no call."""
        client = MagicMock()
        client.async_get_all_user_counts = AsyncMock(return_value={})
        client.async_get_playlist_count = AsyncMock(return_value=0)
        client.async_get_next_up = AsyncMock(return_value=[])
        client.async_get_resumable_items = AsyncMock(return_value=[])
        client.async_get_latest_media = AsyncMock(return_value=[])
        client.async_get_suggestions = AsyncMock(return_value=[])

        coordinator = EmbyDiscoveryCoordinator(
            hass=MagicMock(),
            client=client,
            server_id="srv",
            config_entry=MagicMock(options={}),
            user_id="user-123",
            families=frozenset(DiscoveryFamily) - {DiscoveryFamily.USER_COUNTS},
        )

        await coordinator._async_update_data()

        assert client.async_get_all_user_counts.await_count == 0
        assert client.async_get_playlist_count.await_count == 0


class TestLiveTvRecordingCountUsesTotal:
    """Live TV recording sensor counts via TotalRecordCount, not a materialised list (#367)."""

    @pytest.mark.asyncio
    async def test_server_recording_count_reads_total_not_list(self) -> None:
        from custom_components.embymedia.coordinator_sensors import EmbyServerCoordinator

        client = MagicMock()
        client.async_get_server_info = AsyncMock(return_value={"Version": "4.9.2.0"})
        client.async_get_scheduled_tasks = AsyncMock(return_value=[])
        client.async_get_live_tv_info = AsyncMock(
            return_value={
                "IsEnabled": True,
                "TunerCount": 2,
                "ActiveRecordingCount": 0,
                "EnabledUsers": ["user-123"],
            }
        )
        client.async_get_timers = AsyncMock(return_value=[])
        client.async_get_series_timers = AsyncMock(return_value=[])
        client.async_get_recording_count = AsyncMock(return_value=TOTAL_ITEMS)
        client.async_get_activity_log = AsyncMock(return_value={"Items": [], "TotalRecordCount": 0})
        client.async_get_devices = AsyncMock(return_value={"Items": []})
        client.async_get_plugins = AsyncMock(return_value=[])

        coordinator = EmbyServerCoordinator(
            hass=MagicMock(),
            client=client,
            server_id="srv",
            server_name="Srv",
            config_entry=MagicMock(options={}),
        )

        data = await coordinator._async_update_data()

        assert data["recording_count"] == TOTAL_ITEMS
        client.async_get_recording_count.assert_awaited_once_with(user_id="user-123")


class TestCountCapWarning:
    """A capped fallback count is logged, so it is distinguishable from an exact one (#367)."""

    @pytest.mark.asyncio
    async def test_capped_fallback_logs_warning_and_keeps_value(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        import logging

        server = FakeEmbyItemsServer(TOTAL_ITEMS * 10, report_total=False)
        client = _client_for(server)

        with caplog.at_level(logging.WARNING, logger="custom_components.embymedia.api"):
            count = await client.async_get_playlist_count(user_id="user-123")

        # The returned value is unchanged by the cap.
        assert count == COUNT_PAGE_SIZE * COUNT_FALLBACK_MAX_PAGES
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        message = warnings[0].getMessage()
        assert "capped" in message
        assert "/Users/user-123/Items" in message
        assert str(COUNT_FALLBACK_MAX_PAGES * COUNT_PAGE_SIZE) in message

    @pytest.mark.asyncio
    async def test_exact_fallback_logs_no_warning(self, caplog: pytest.LogCaptureFixture) -> None:
        import logging

        server = FakeEmbyItemsServer(250, report_total=False)
        client = _client_for(server)

        with caplog.at_level(logging.WARNING, logger="custom_components.embymedia.api"):
            assert await client.async_get_playlist_count(user_id="user-123") == 250

        assert [r for r in caplog.records if r.levelno == logging.WARNING] == []
