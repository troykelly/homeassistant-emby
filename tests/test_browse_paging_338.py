"""Tests for issue #338: browse views must page past the first 100 items.

Every test drives the public browse path (EmbyMediaSource.async_browse_media)
against a mocked Emby client that honours StartIndex and Limit over a library
of 250 items, the way the real /Users/{id}/Items endpoint does.

Acceptance criteria:
1. A 250-item letter view shows page 1 (100 items) plus a next-page node whose
   identifier carries StartIndex 100; following it returns items 101-200 with
   a previous node; the last page returns the remaining 50 with no next node.
2. Following next-page nodes reaches the whole set; a short page ends paging.
3. Every paged list view (letter, year, decade, genre, studio, collections,
   library, season, folder, music) gets the same paging.
"""

from __future__ import annotations

import logging
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.media_source import MediaSourceItem
from homeassistant.core import HomeAssistant

from custom_components.embymedia.const import CONF_USER_ID, DOMAIN, EmbyItemsResponse
from custom_components.embymedia.media_source import (
    EmbyMediaSource,
    has_more_pages,
    split_page_marker,
)
from tests.ha_test_support import MockConfigEntry

SERVER_ID = "test-server-id-12345"
USER_ID = "user-a"
TOTAL_ITEMS = 250
PAGE_SIZE = 100
NEXT_PREFIX = "Next page"
PREVIOUS_PREFIX = "Previous page"


def _make_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Create a user-scoped config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Test Emby Server",
        options={},
        data={
            "host": "emby.local",
            "port": 8096,
            "ssl": False,
            "api_key": "test-api-key-12345",
            "verify_ssl": True,
            CONF_USER_ID: USER_ID,
        },
        unique_id=SERVER_ID,
        version=1,
    )
    entry.add_to_hass(hass)
    return entry


def _make_paged_coordinator(entry: MockConfigEntry, total: int = TOTAL_ITEMS) -> MagicMock:
    """Build a coordinator whose client serves `total` items with real paging."""
    all_items = [
        {"Id": f"item-{n}", "Name": f"Item {n:03d}", "Type": "Movie"} for n in range(total)
    ]

    async def _get_items(user_id: str, **kwargs: object) -> dict[str, object]:
        start = int(str(kwargs.get("start_index", 0)))
        limit = int(str(kwargs.get("limit", PAGE_SIZE)))
        return {
            "Items": all_items[start : start + limit],
            "TotalRecordCount": total,
            "StartIndex": start,
        }

    client = MagicMock()
    client.async_get_items = AsyncMock(side_effect=_get_items)
    client.async_get_users = AsyncMock(
        return_value=[{"Id": USER_ID, "Name": "Alice", "Policy": {"IsDisabled": False}}]
    )

    coordinator = MagicMock()
    coordinator.server_id = SERVER_ID
    coordinator.server_name = "Test Emby Server"
    coordinator.client = client
    coordinator.config_entry = entry
    coordinator.data = {}
    entry.runtime_data = MagicMock(session_coordinator=coordinator)
    return coordinator


def _split(children: list[object]) -> tuple[list[str], list[str], list[str]]:
    """Return (item titles, next-node identifiers, previous-node identifiers)."""
    titles: list[str] = []
    nexts: list[str] = []
    previous: list[str] = []
    for child in children:
        title = str(getattr(child, "title", ""))
        identifier = str(getattr(child, "identifier", ""))
        if title.startswith(NEXT_PREFIX):
            nexts.append(identifier)
        elif title.startswith(PREVIOUS_PREFIX):
            previous.append(identifier)
        else:
            titles.append(title)
    return titles, nexts, previous


async def _browse(hass: HomeAssistant, identifier: str) -> list[object]:
    """Browse one identifier through the public media source and return children."""
    media_source = EmbyMediaSource(hass)
    result = await media_source.async_browse_media(MediaSourceItem(hass, DOMAIN, identifier, None))
    assert result.children is not None
    return list(result.children)


LETTER_S = f"{SERVER_ID}/movieazletter/lib-movies/S"


class TestLetterViewPaging338:
    """Acceptance 1: the 250-item movie letter view, page by page."""

    @pytest.mark.asyncio
    async def test_first_page_has_100_items_and_next_node_with_start_index_100(
        self, hass: HomeAssistant
    ) -> None:
        """The first page shows 100 items and a next node carrying StartIndex 100."""
        coordinator = _make_paged_coordinator(_make_entry(hass))

        titles, nexts, previous = _split(await _browse(hass, LETTER_S))

        assert len(titles) == PAGE_SIZE
        assert titles[0] == "Item 000"
        assert titles[-1] == "Item 099"
        assert nexts == [f"{SERVER_ID}/movieazletter/lib-movies/S/page/100"]
        assert previous == []
        coordinator.client.async_get_items.assert_called_with(
            USER_ID,
            parent_id="lib-movies",
            include_item_types="Movie",
            recursive=True,
            name_starts_with="S",
            limit=PAGE_SIZE,
            start_index=0,
        )

    @pytest.mark.asyncio
    async def test_next_node_returns_items_101_to_200_with_previous_node(
        self, hass: HomeAssistant
    ) -> None:
        """Following the next node requests StartIndex 100 and returns items 101-200."""
        coordinator = _make_paged_coordinator(_make_entry(hass))

        _, nexts, _ = _split(await _browse(hass, LETTER_S))
        titles, next_nodes, previous = _split(await _browse(hass, nexts[0]))

        assert titles[0] == "Item 100"
        assert titles[-1] == "Item 199"
        assert len(titles) == PAGE_SIZE
        assert next_nodes == [f"{SERVER_ID}/movieazletter/lib-movies/S/page/200"]
        assert previous == [f"{SERVER_ID}/movieazletter/lib-movies/S/page/0"]
        coordinator.client.async_get_items.assert_called_with(
            USER_ID,
            parent_id="lib-movies",
            include_item_types="Movie",
            recursive=True,
            name_starts_with="S",
            limit=PAGE_SIZE,
            start_index=100,
        )

    @pytest.mark.asyncio
    async def test_last_page_returns_remainder_with_no_next_node(self, hass: HomeAssistant) -> None:
        """The final page holds the remaining 50 items and no next node."""
        _make_paged_coordinator(_make_entry(hass))

        titles, next_nodes, previous = _split(
            await _browse(hass, f"{SERVER_ID}/movieazletter/lib-movies/S/page/200")
        )

        assert len(titles) == 50
        assert titles[0] == "Item 200"
        assert titles[-1] == "Item 249"
        assert next_nodes == []
        assert previous == [f"{SERVER_ID}/movieazletter/lib-movies/S/page/100"]


PAGED_VIEWS: list[str] = [
    f"{SERVER_ID}/movieazletter/lib-movies/S",
    f"{SERVER_ID}/tvazletter/lib-tv/S",
    f"{SERVER_ID}/movieyearitems/lib-movies/2024",
    f"{SERVER_ID}/moviedecadeitems/lib-movies/2020s",
    f"{SERVER_ID}/moviegenreitems/lib-movies/g1",
    f"{SERVER_ID}/moviestudioitems/lib-movies/st1",
    f"{SERVER_ID}/moviecollection/lib-movies",
    f"{SERVER_ID}/tvyearitems/lib-tv/2024",
    f"{SERVER_ID}/tvdecadeitems/lib-tv/2020s",
    f"{SERVER_ID}/tvgenreitems/lib-tv/g1",
    f"{SERVER_ID}/tvstudioitems/lib-tv/st1",
    f"{SERVER_ID}/library/lib-movies",
    f"{SERVER_ID}/musicgenreitems/lib-music/g1",
]


class TestEveryPagedViewAcceptance338:
    """Acceptance 2 and 3: every capped view reaches the whole set by following nodes."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("identifier", PAGED_VIEWS)
    async def test_following_next_nodes_reaches_whole_library(
        self, hass: HomeAssistant, identifier: str
    ) -> None:
        """Walking next nodes from page 1 yields all 250 distinct items in 3 pages."""
        coordinator = _make_paged_coordinator(_make_entry(hass))

        titles: list[str] = []
        pages = 0
        current = identifier
        while True:
            pages += 1
            page_titles, next_nodes, _ = _split(await _browse(hass, current))
            titles.extend(page_titles)
            if not next_nodes:
                break
            current = next_nodes[0]

        assert pages == 3
        assert len(titles) == TOTAL_ITEMS
        assert len(set(titles)) == TOTAL_ITEMS
        starts = [
            int(str(call.kwargs["start_index"]))
            for call in coordinator.client.async_get_items.call_args_list
        ]
        assert starts == [0, 100, 200]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("identifier", PAGED_VIEWS)
    async def test_short_page_ends_paging(self, hass: HomeAssistant, identifier: str) -> None:
        """A server returning fewer items than the page size ends paging."""
        coordinator = _make_paged_coordinator(_make_entry(hass), total=40)

        titles, next_nodes, previous = _split(await _browse(hass, identifier))

        assert len(titles) == 40
        assert next_nodes == []
        assert previous == []
        assert coordinator.client.async_get_items.await_count == 1


class TestPagingEdgeCases338:
    """Identifier and boundary edge cases for the paging helpers."""

    @pytest.mark.asyncio
    async def test_exact_multiple_of_page_size_has_no_trailing_next_node(
        self, hass: HomeAssistant
    ) -> None:
        """A library of exactly 200 items: page 2 is full but ends the set."""
        coordinator = _make_paged_coordinator(_make_entry(hass), total=200)

        _, next_nodes, _ = _split(await _browse(hass, f"{SERVER_ID}/moviecollection/lib-movies"))
        assert next_nodes == [f"{SERVER_ID}/moviecollection/lib-movies/page/100"]

        titles, next_nodes, previous = _split(
            await _browse(hass, f"{SERVER_ID}/moviecollection/lib-movies/page/100")
        )
        assert len(titles) == PAGE_SIZE
        assert next_nodes == []
        assert previous == [f"{SERVER_ID}/moviecollection/lib-movies/page/0"]
        assert coordinator.client.async_get_items.await_count == 2


# ---------------------------------------------------------------------------
# Issue #432: a full page with an unusable TotalRecordCount must keep paging.
# ---------------------------------------------------------------------------


def _full_page(count: int = PAGE_SIZE) -> list[dict[str, str]]:
    """Return `count` placeholder browse items."""
    return [{"Id": f"id-{n}", "Name": f"n{n}"} for n in range(count)]


def _response(items: list[dict[str, str]], **extra: object) -> EmbyItemsResponse:
    """Build a response with the given items and optional extra/override keys."""
    payload: dict[str, object] = {"Items": items, "StartIndex": 0, **extra}
    return cast(EmbyItemsResponse, payload)


class TestHasMorePagesIssue432:
    """Rule table for has_more_pages (issue #432). Cases (a)-(c) are the #432 fix; (d), (e) and the valid-total cases pin pre-existing #338 behaviour."""

    def test_missing_total_with_full_page_returns_true(self) -> None:
        """(a) TotalRecordCount absent and page full: maybe-more."""
        assert has_more_pages(_response(_full_page()), 0) is True

    def test_zero_total_with_full_page_returns_true(self) -> None:
        """(b) TotalRecordCount 0 and page full: maybe-more, not a stop."""
        assert has_more_pages(_response(_full_page(), TotalRecordCount=0), 0) is True

    @pytest.mark.parametrize("bad", [None, "abc", "12", True, False, 3.5])
    def test_unusable_total_with_full_page_returns_true(self, bad: object) -> None:
        """(c) None, non-numeric, string, bool or float count: maybe-more."""
        assert has_more_pages(_response(_full_page(), TotalRecordCount=bad), 0) is True

    def test_valid_total_reached_returns_false(self) -> None:
        """(d) Full page whose end reaches a valid count: no more pages."""
        assert has_more_pages(_response(_full_page(), TotalRecordCount=100), 0) is False

    def test_valid_total_beyond_page_returns_true(self) -> None:
        """Full page with a positive count past start+len: more pages."""
        assert has_more_pages(_response(_full_page(), TotalRecordCount=250), 0) is True

    @pytest.mark.parametrize("total", [None, 0, 250, 1000])
    def test_short_page_returns_false_regardless_of_count(self, total: int | None) -> None:
        """(e) A short page always ends paging, whatever the count says."""
        items = _full_page(PAGE_SIZE - 1)
        result = _response(items) if total is None else _response(items, TotalRecordCount=total)
        assert has_more_pages(result, 0) is False

    def test_empty_full_page_is_not_a_full_page(self) -> None:
        """An empty page is short, so paging stops even with no count."""
        assert has_more_pages(_response([]), 0) is False


class TestMalformedPageMarkerIssue432:
    """Malformed /page/<x> marker resolves to page 1 of the base view."""

    @pytest.mark.asyncio
    async def test_non_numeric_marker_browses_page_one_of_base_view(
        self, hass: HomeAssistant
    ) -> None:
        """/page/abc is ignored: StartIndex 0 and the base view is returned."""
        coordinator = _make_paged_coordinator(_make_entry(hass))

        titles, next_nodes, previous = _split(
            await _browse(hass, f"{SERVER_ID}/movieazletter/lib-movies/S/page/abc")
        )

        assert len(titles) == PAGE_SIZE
        assert titles[0] == "Item 000"
        assert previous == []
        assert next_nodes == [f"{SERVER_ID}/movieazletter/lib-movies/S/page/100"]
        assert coordinator.client.async_get_items.call_args.kwargs["start_index"] == 0


class TestUnmatchedPageMarkerLogIssue435:
    """A /page/ suffix that does not match is logged at debug level (issue #435)."""

    def test_unmatched_marker_logs_debug(self, caplog: pytest.LogCaptureFixture) -> None:
        """/page/abc is not a marker: the id is returned unchanged and debug is logged."""
        with caplog.at_level(logging.DEBUG, logger="custom_components.embymedia.media_source"):
            base, start = split_page_marker(f"{SERVER_ID}/movieazletter/lib/S/page/abc")

        assert base == f"{SERVER_ID}/movieazletter/lib/S/page/abc"
        assert start == 0
        assert any(
            record.levelno == logging.DEBUG and "page/abc" in record.getMessage()
            for record in caplog.records
        )

    def test_matched_marker_does_not_log(self, caplog: pytest.LogCaptureFixture) -> None:
        """A valid /page/<n> marker is split silently."""
        with caplog.at_level(logging.DEBUG, logger="custom_components.embymedia.media_source"):
            base, start = split_page_marker(f"{SERVER_ID}/movieazletter/lib/S/page/100")

        assert base == f"{SERVER_ID}/movieazletter/lib/S"
        assert start == 100
        assert not [
            r for r in caplog.records if r.name == "custom_components.embymedia.media_source"
        ]
