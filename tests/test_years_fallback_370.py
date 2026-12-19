"""Tests for the bounded, paged years fallback and per-scope sharing (#370).

The fake library below serves ``/Users/{id}/Items`` pages honouring
``StartIndex`` and ``Limit`` exactly like Emby does, so the tests observe the
real call pattern (peak rows per response, number of traversals, cancellation)
rather than a single mocked response.
"""

from __future__ import annotations

import asyncio
import logging
import math
from contextlib import suppress
from dataclasses import dataclass, field
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.exceptions import (
    EmbyInvalidResponseError,
    EmbyNotFoundError,
    EmbyServerError,
)


@dataclass
class FakeLibrary:
    """A library whose rows carry an optional ProductionYear per row."""

    years_by_user: dict[str, list[int | None]]
    report_total: bool = True
    block_at_item_call: int | None = None
    calls: list[str] = field(default_factory=list)
    item_calls: list[str] = field(default_factory=list)
    peak_rows: int = 0
    reached_block: asyncio.Event = field(default_factory=asyncio.Event)
    gate: asyncio.Event = field(default_factory=asyncio.Event)

    async def request(
        self,
        method: str,
        endpoint: str,
        include_auth: bool = True,
    ) -> dict[str, object]:
        """Serve item pages and report /Years as absent."""
        self.calls.append(endpoint)
        await asyncio.sleep(0)
        if endpoint.startswith("/Years"):
            raise EmbyNotFoundError("404 Not Found")

        self.item_calls.append(endpoint)
        if self.block_at_item_call is not None and len(self.item_calls) == self.block_at_item_call:
            self.reached_block.set()
            await self.gate.wait()

        path = urlsplit(endpoint).path
        user_id = path.split("/")[2]
        params = parse_qs(urlsplit(endpoint).query)
        # Legacy single-request fallback sends no StartIndex and Limit=10000.
        start = int(params.get("StartIndex", ["0"])[0])
        limit = int(params.get("Limit", ["10000"])[0])
        library = self.years_by_user[user_id]
        rows: list[dict[str, object]] = []
        for index in range(start, min(start + limit, len(library))):
            row: dict[str, object] = {"Id": str(index), "Name": f"item {index}", "Type": "Movie"}
            year = library[index]
            if year is not None:
                row["ProductionYear"] = year
            rows.append(row)
        self.peak_rows = max(self.peak_rows, len(rows))
        response: dict[str, object] = {"Items": rows}
        if self.report_total:
            response["TotalRecordCount"] = len(library)
        return response


def _library_with_late_year(total: int = 10_001) -> list[int | None]:
    """Rows of year 2000 with one row carrying 1901 at position 10,001 (index 10000)."""
    years: list[int | None] = [2000] * (total - 1)
    years.append(1901)
    return years


def _years(result: list[dict[str, str]]) -> list[str]:
    return [item["Name"] for item in result]


class TestYearsProbePolicy:
    """Unsupported /Years probes are suppressed for the client lifetime."""

    @pytest.mark.asyncio
    async def test_unsupported_endpoint_is_probed_once_per_scope(self) -> None:
        library = FakeLibrary(years_by_user={"user-1": [2001]})
        client = EmbyClient(host="emby.local", port=8096, api_key="k")

        with patch.object(client, "_request", new=library.request):
            await client.async_get_years("user-1")
            client.clear_browse_cache()
            await client.async_get_years("user-1")

        assert sum(call.startswith("/Years?") for call in library.calls) == 1

    @pytest.mark.asyncio
    async def test_repeated_not_found_scope_skips_later_years_probe(self) -> None:
        client = EmbyClient(host="emby.local", port=8096, api_key="k")
        client._server_id = "server-a"
        years_calls: list[str] = []

        async def not_found(
            method: str, endpoint: str, include_auth: bool = True
        ) -> dict[str, object]:
            if endpoint.startswith("/Years"):
                years_calls.append(endpoint)
                raise EmbyNotFoundError("404 Not Found")
            return {"Items": [], "TotalRecordCount": 0}

        with patch.object(client, "_request", new=not_found):
            await client.async_get_years("user-1")
            client.clear_browse_cache()
            await client.async_get_years("user-1")

        assert len(years_calls) == 1

    @pytest.mark.asyncio
    async def test_not_found_suppression_is_scoped_to_server(self) -> None:
        client = EmbyClient(host="emby.local", port=8096, api_key="k")
        client._server_id = "server-a"
        years_calls: list[str] = []

        async def server_years(
            method: str, endpoint: str, include_auth: bool = True
        ) -> dict[str, object]:
            if endpoint.startswith("/Years"):
                years_calls.append(client.server_id or "")
                if client.server_id == "server-a":
                    raise EmbyNotFoundError("404 Not Found")
                return {"Items": [{"Name": "2022"}]}
            return {"Items": [], "TotalRecordCount": 0}

        with patch.object(client, "_request", new=server_years):
            await client.async_get_years("user-1")
            client._server_id = "server-b"
            client.clear_browse_cache()
            result = await client.async_get_years("user-1")

        assert years_calls == ["server-a", "server-b"]
        assert _years(result) == ["2022"]

    @pytest.mark.asyncio
    async def test_server_error_does_not_mark_scope_unsupported(self) -> None:
        library = FakeLibrary(years_by_user={"user-1": [2001]})
        client = EmbyClient(host="emby.local", port=8096, api_key="k")
        original = library.request
        calls = 0

        async def transient_years_error(
            method: str, endpoint: str, include_auth: bool = True
        ) -> dict[str, object]:
            nonlocal calls
            if endpoint.startswith("/Years"):
                library.calls.append(endpoint)
                calls += 1
                if calls == 1:
                    raise EmbyServerError("temporary server error")
                return {"Items": [{"Name": "2001"}]}
            return await original(method, endpoint, include_auth)

        with patch.object(client, "_request", new=transient_years_error):
            await client.async_get_years("user-1")
            client.clear_browse_cache()
            result = await client.async_get_years("user-1")

        assert calls == 2
        assert _years(result) == ["2001"]

    @pytest.mark.asyncio
    async def test_malformed_json_does_not_mark_scope_unsupported(self) -> None:
        client = EmbyClient(host="emby.local", port=8096, api_key="k")
        calls = 0

        async def malformed_then_valid(
            method: str, endpoint: str, include_auth: bool = True
        ) -> dict[str, object]:
            nonlocal calls
            if endpoint.startswith("/Years"):
                calls += 1
                if calls == 1:
                    raise EmbyInvalidResponseError("Server returned invalid JSON")
                return {"Items": [{"Name": "2022"}]}
            return {"Items": [], "TotalRecordCount": 0}

        with patch.object(client, "_request", new=malformed_then_valid):
            await client.async_get_years("user-1")
            client.clear_browse_cache()
            result = await client.async_get_years("user-1")

        assert calls == 2
        assert _years(result) == ["2022"]

    @pytest.mark.asyncio
    async def test_empty_successful_response_does_not_mark_scope_unsupported(self) -> None:
        library = FakeLibrary(years_by_user={"user-1": [2001]})
        client = EmbyClient(host="emby.local", port=8096, api_key="k")
        original = library.request

        async def empty_years(
            method: str, endpoint: str, include_auth: bool = True
        ) -> dict[str, object]:
            if endpoint.startswith("/Years"):
                library.calls.append(endpoint)
                return {"Items": []}
            return await original(method, endpoint, include_auth)

        with patch.object(client, "_request", new=empty_years):
            await client.async_get_years("user-1")
            client.clear_browse_cache()
            await client.async_get_years("user-1")

        assert sum(call.startswith("/Years?") for call in library.calls) == 2


class TestPagedYearsFallback:
    """Acceptance (1): a year beyond row 10,000 is found; peak rows are bounded."""

    @pytest.mark.asyncio
    async def test_year_first_seen_at_item_10001_is_included(self) -> None:
        library = FakeLibrary(years_by_user={"user-1": _library_with_late_year()})
        client = EmbyClient(host="emby.local", port=8096, api_key="k")

        with patch.object(client, "_request", new=library.request):
            result = await client.async_get_years("user-1")

        assert "1901" in _years(result)
        assert "2000" in _years(result)

    @pytest.mark.asyncio
    async def test_peak_rows_per_response_never_exceed_page_limit(self) -> None:
        library = FakeLibrary(years_by_user={"user-1": _library_with_late_year()})
        client = EmbyClient(host="emby.local", port=8096, api_key="k")

        with patch.object(client, "_request", new=library.request):
            await client.async_get_years("user-1")

        page_limit = int(parse_qs(urlsplit(library.item_calls[0]).query)["Limit"][0])
        assert 0 < page_limit <= 500
        assert library.peak_rows <= page_limit
        # Pages advance by StartIndex and cover all 10,001 rows exactly once.
        starts = [int(parse_qs(urlsplit(c).query)["StartIndex"][0]) for c in library.item_calls]
        assert starts == [i * page_limit for i in range(len(starts))]
        assert len(library.item_calls) == math.ceil(10_001 / page_limit)

    @pytest.mark.asyncio
    async def test_stops_when_total_record_count_is_reached(self) -> None:
        library = FakeLibrary(years_by_user={"user-1": [2001] * 1000})
        client = EmbyClient(host="emby.local", port=8096, api_key="k")

        with patch.object(client, "_request", new=library.request):
            await client.async_get_years("user-1")

        # Two full pages reach TotalRecordCount=1000; no third request is made.
        assert len(library.item_calls) == 2

    @pytest.mark.asyncio
    async def test_stops_on_short_page_without_total_record_count(self) -> None:
        library = FakeLibrary(
            years_by_user={"user-1": [2001] * 1000},
            report_total=False,
        )
        client = EmbyClient(host="emby.local", port=8096, api_key="k")

        with patch.object(client, "_request", new=library.request):
            result = await client.async_get_years("user-1")

        assert _years(result) == ["2001"]
        # Third page is the empty short page that terminates the walk.
        assert len(library.item_calls) == 3

    @pytest.mark.asyncio
    async def test_rows_without_production_year_are_ignored(self) -> None:
        library = FakeLibrary(years_by_user={"user-1": [None, 1999, None, 1999]})
        client = EmbyClient(host="emby.local", port=8096, api_key="k")

        with patch.object(client, "_request", new=library.request):
            result = await client.async_get_years("user-1")

        assert _years(result) == ["1999"]

    @pytest.mark.asyncio
    async def test_page_cap_bounds_a_server_that_never_ends(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        library = FakeLibrary(
            years_by_user={"user-1": [2005] * 3000},
            report_total=False,
        )
        client = EmbyClient(host="emby.local", port=8096, api_key="k")

        with (
            patch("custom_components.embymedia.api.YEARS_FALLBACK_MAX_PAGES", 2),
            patch.object(client, "_request", new=library.request),
            caplog.at_level(logging.WARNING),
        ):
            result = await client.async_get_years("user-1")

        assert len(library.item_calls) == 2
        assert _years(result) == ["2005"]
        assert "page limit" in caplog.text


class TestCancellation:
    """Acceptance (1): a cancelled browse stops paging."""

    @pytest.mark.asyncio
    async def test_cancelled_browse_makes_no_further_calls(self) -> None:
        library = FakeLibrary(
            years_by_user={"user-1": _library_with_late_year()},
            block_at_item_call=2,
        )
        client = EmbyClient(host="emby.local", port=8096, api_key="k")

        with patch.object(client, "_request", new=library.request):
            task = asyncio.create_task(client.async_get_years("user-1"))
            await asyncio.wait_for(library.reached_block.wait(), timeout=5)
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            calls_at_cancel = len(library.calls)
            for _ in range(20):
                await asyncio.sleep(0)

        assert len(library.item_calls) == 2
        assert len(library.calls) == calls_at_cancel


class TestSharedScans:
    """Acceptance (2): identical cold browses share one traversal; users never do."""

    @pytest.mark.asyncio
    async def test_two_simultaneous_cold_browses_traverse_once(self) -> None:
        library = FakeLibrary(years_by_user={"user-1": [2010] * 1200 + [1901]})
        client = EmbyClient(host="emby.local", port=8096, api_key="k")

        with patch.object(client, "_request", new=library.request):
            first, second = await asyncio.gather(
                client.async_get_years("user-1"),
                client.async_get_years("user-1"),
            )

        page_limit = int(parse_qs(urlsplit(library.item_calls[0]).query)["Limit"][0])
        assert first == second
        assert "1901" in _years(first)
        # One traversal: every page is fetched once, shared by both browses.
        assert len(library.item_calls) == math.ceil(1201 / page_limit)
        starts = [int(parse_qs(urlsplit(c).query)["StartIndex"][0]) for c in library.item_calls]
        assert len(set(starts)) == len(starts)

    @pytest.mark.asyncio
    async def test_different_users_never_share_results(self) -> None:
        library = FakeLibrary(
            years_by_user={
                "user-1": [2020] * 10,
                "user-2": [1950] * 10,
            },
        )
        client = EmbyClient(host="emby.local", port=8096, api_key="k")

        with patch.object(client, "_request", new=library.request):
            first, second = await asyncio.gather(
                client.async_get_years("user-1"),
                client.async_get_years("user-2"),
            )

        assert _years(first) == ["2020"]
        assert _years(second) == ["1950"]
        users_hit = {c.split("/")[2] for c in library.item_calls}
        assert users_hit == {"user-1", "user-2"}

    def test_scope_key_includes_server_and_user(self) -> None:
        client = EmbyClient(host="emby.local", port=8096, api_key="k")
        client._server_id = "server-a"
        key_a = client._years_scope_key("user-1", None, None)
        client._server_id = "server-b"
        key_b = client._years_scope_key("user-1", None, None)

        assert key_a != key_b
        assert client._years_scope_key("user-1", None, None) != client._years_scope_key(
            "user-2", None, None
        )


class TestCapReachedNotCached:
    """Review fix (1): a walk that hits the page cap is partial and must not be cached."""

    @pytest.mark.asyncio
    async def test_capped_walk_is_not_cached_and_next_browse_retraverses(self) -> None:
        library = FakeLibrary(
            years_by_user={"user-1": [2005] * 3000},
            report_total=False,
        )
        client = EmbyClient(host="emby.local", port=8096, api_key="k")

        with (
            patch("custom_components.embymedia.api.YEARS_FALLBACK_MAX_PAGES", 2),
            patch.object(client, "_request", new=library.request),
        ):
            first = await client.async_get_years("user-1")
            calls_after_first = len(library.item_calls)
            second = await client.async_get_years("user-1")

        assert _years(first) == ["2005"]
        assert _years(second) == ["2005"]
        # The partial walk was not cached, so the second browse traverses again.
        assert calls_after_first == 2
        assert len(library.item_calls) == 4

    @pytest.mark.asyncio
    async def test_complete_walk_is_still_cached(self) -> None:
        library = FakeLibrary(years_by_user={"user-1": [2001] * 1000})
        client = EmbyClient(host="emby.local", port=8096, api_key="k")

        with patch.object(client, "_request", new=library.request):
            await client.async_get_years("user-1")
            calls_after_first = len(library.item_calls)
            await client.async_get_years("user-1")

        # A complete walk is cached: the second browse makes no item calls.
        assert len(library.item_calls) == calls_after_first


class TestStableSecondarySort:
    """Review fix (2): paging needs a stable secondary sort key at page boundaries."""

    @pytest.mark.asyncio
    async def test_fallback_request_carries_secondary_sort_key(self) -> None:
        library = FakeLibrary(years_by_user={"user-1": [2000] * 3})
        client = EmbyClient(host="emby.local", port=8096, api_key="k")

        with patch.object(client, "_request", new=library.request):
            await client.async_get_years("user-1")

        query = parse_qs(urlsplit(library.item_calls[0]).query)
        assert query["SortBy"] == ["ProductionYear,SortName"]
        assert query["SortOrder"] == ["Descending"]
