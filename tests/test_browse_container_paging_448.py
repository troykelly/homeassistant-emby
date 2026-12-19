"""Tests for issue #448: playlist, collection and box set children page in the media source.

Container children were returned unpaged, so a large playlist or collection
produced an unbounded child list. Container branches now request one bounded
page at a time (StartIndex and Limit), emit previous and next navigation
nodes, and follow the paging used for library views (#338).

Every test drives the public browse path (EmbyMediaSource.async_browse_media)
against a mocked Emby client that honours start_index and limit over a
container of 250 items, the way the real endpoints do.

Acceptance criteria:
1. A 250-item playlist shows page 1 (100 children) plus a next-page node with
   StartIndex 100; following it returns items 101-200 with previous and next
   nodes; the last page returns the remaining 50 with no next node.
2. The same paging holds for collections and box sets.
3. The API client sends StartIndex and Limit for playlist and collection items.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.media_source import BrowseMediaSource, MediaSourceItem
from homeassistant.core import HomeAssistant

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import CONF_USER_ID, DOMAIN, EmbyBrowseItem
from custom_components.embymedia.media_source import BROWSE_PAGE_SIZE, EmbyMediaSource
from tests.ha_test_support import MockConfigEntry

SERVER_ID = "test-server-id-448"
USER_ID = "user-448"
PLAYLIST_ID = "pl-448"
COLLECTION_ID = "col-448"
TOTAL_ITEMS = 250
PAGE_SIZE = 100
NEXT_PREFIX = "Next page"
PREVIOUS_PREFIX = "Previous page"

ALL_ITEMS: list[EmbyBrowseItem] = [
    {"Id": f"item-{n}", "Name": f"Item {n:03d}", "Type": "Audio"} for n in range(TOTAL_ITEMS)
]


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


def _page_of(start_index: int, limit: int | None) -> list[EmbyBrowseItem]:
    """Return the slice of ALL_ITEMS that a paged endpoint serves."""
    size = TOTAL_ITEMS if limit is None else limit
    return ALL_ITEMS[start_index : start_index + size]


def _make_coordinator(entry: MockConfigEntry) -> MagicMock:
    """Build a coordinator whose container endpoints honour start_index and limit."""

    async def _playlist(
        user_id: str,
        playlist_id: str,
        *,
        start_index: int = 0,
        limit: int | None = None,
    ) -> list[EmbyBrowseItem]:
        return _page_of(start_index, limit)

    async def _collection(
        user_id: str,
        collection_id: str,
        *,
        start_index: int = 0,
        limit: int | None = None,
    ) -> list[EmbyBrowseItem]:
        return _page_of(start_index, limit)

    client = MagicMock()
    client.async_get_users = AsyncMock(
        return_value=[{"Id": USER_ID, "Name": "Alice", "Policy": {"IsDisabled": False}}]
    )
    client.async_get_items = AsyncMock(return_value={"Items": [], "TotalRecordCount": 0})
    client.async_get_playlist_items = AsyncMock(side_effect=_playlist)
    client.async_get_collection_items = AsyncMock(side_effect=_collection)

    coordinator = MagicMock()
    coordinator.server_id = SERVER_ID
    coordinator.server_name = "Test Emby Server"
    coordinator.client = client
    coordinator.config_entry = entry
    coordinator.data = {}
    coordinator.get_image_url = MagicMock(return_value="http://emby.local/image.jpg")
    entry.runtime_data = MagicMock(session_coordinator=coordinator)
    return coordinator


async def _browse(hass: HomeAssistant, identifier: str) -> list[BrowseMediaSource]:
    """Browse one identifier through the public media source; return its children."""
    media_source = EmbyMediaSource(hass)
    result = await media_source.async_browse_media(MediaSourceItem(hass, DOMAIN, identifier, None))
    assert result.children is not None
    return list(result.children)


def _nav(children: list[BrowseMediaSource], prefix: str) -> list[str]:
    """Return identifiers of navigation nodes whose title starts with prefix."""
    return [child.identifier or "" for child in children if (child.title or "").startswith(prefix)]


def _content(children: list[BrowseMediaSource]) -> list[BrowseMediaSource]:
    """Return the non-navigation children."""
    return [
        child
        for child in children
        if not (child.title or "").startswith((NEXT_PREFIX, PREVIOUS_PREFIX))
    ]


class TestPlaylistPagingIssue448:
    """Acceptance 1: playlist children page past the first 100 items."""

    @pytest.mark.asyncio
    async def test_first_page_has_100_children_and_next_node(self, hass: HomeAssistant) -> None:
        """Page 1 shows 100 children and a next-page node carrying StartIndex 100."""
        coordinator = _make_coordinator(_make_entry(hass))

        children = await _browse(hass, f"{SERVER_ID}/playlist/{PLAYLIST_ID}")

        assert len(_content(children)) == PAGE_SIZE
        assert _nav(children, NEXT_PREFIX) == [f"{SERVER_ID}/playlist/{PLAYLIST_ID}/page/100"]
        assert _nav(children, PREVIOUS_PREFIX) == []
        coordinator.client.async_get_playlist_items.assert_awaited_once_with(
            USER_ID, PLAYLIST_ID, start_index=0, limit=BROWSE_PAGE_SIZE + 1
        )

    @pytest.mark.asyncio
    async def test_second_page_has_items_101_to_200_with_previous_and_next(
        self, hass: HomeAssistant
    ) -> None:
        """Following the next node returns items 101-200 with previous and next nodes."""
        coordinator = _make_coordinator(_make_entry(hass))

        children = await _browse(hass, f"{SERVER_ID}/playlist/{PLAYLIST_ID}/page/100")

        content = _content(children)
        titles = [child.title for child in content]
        assert titles[0] == "Item 100"
        assert titles[-1] == "Item 199"
        assert len(content) == PAGE_SIZE
        assert _nav(children, PREVIOUS_PREFIX) == [f"{SERVER_ID}/playlist/{PLAYLIST_ID}/page/0"]
        assert _nav(children, NEXT_PREFIX) == [f"{SERVER_ID}/playlist/{PLAYLIST_ID}/page/200"]
        coordinator.client.async_get_playlist_items.assert_awaited_with(
            USER_ID, PLAYLIST_ID, start_index=100, limit=BROWSE_PAGE_SIZE + 1
        )

    @pytest.mark.asyncio
    async def test_last_page_has_remainder_and_no_next_node(self, hass: HomeAssistant) -> None:
        """The last page returns the remaining 50 children with no next node."""
        _make_coordinator(_make_entry(hass))

        children = await _browse(hass, f"{SERVER_ID}/playlist/{PLAYLIST_ID}/page/200")

        assert len(_content(children)) == TOTAL_ITEMS - 200
        assert _nav(children, NEXT_PREFIX) == []
        assert _nav(children, PREVIOUS_PREFIX) == [f"{SERVER_ID}/playlist/{PLAYLIST_ID}/page/100"]

    @pytest.mark.asyncio
    async def test_following_next_nodes_reaches_whole_playlist(self, hass: HomeAssistant) -> None:
        """Following next nodes from page 1 reaches every one of the 250 children."""
        _make_coordinator(_make_entry(hass))
        identifier = f"{SERVER_ID}/playlist/{PLAYLIST_ID}"
        seen: list[str] = []

        while True:
            children = await _browse(hass, identifier)
            content = _content(children)
            assert len(content) <= PAGE_SIZE
            seen.extend(str(child.title) for child in content)
            next_nodes = _nav(children, NEXT_PREFIX)
            if not next_nodes:
                break
            identifier = next_nodes[0]

        assert seen == [item["Name"] for item in ALL_ITEMS]


class TestCollectionPagingIssue448:
    """Acceptance 2: collection and box set children page past the first 100 items."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("content_type", ["collection", "boxset"])
    async def test_collection_pages_with_next_and_previous_nodes(
        self, hass: HomeAssistant, content_type: str
    ) -> None:
        """A collection or box set pages: page 1 then next, page 2 then previous and next."""
        coordinator = _make_coordinator(_make_entry(hass))
        base = f"{SERVER_ID}/{content_type}/{COLLECTION_ID}"

        first = await _browse(hass, base)
        assert len(_content(first)) == PAGE_SIZE
        assert _nav(first, NEXT_PREFIX) == [f"{base}/page/100"]

        second = await _browse(hass, f"{base}/page/100")
        assert len(_content(second)) == PAGE_SIZE
        assert _nav(second, PREVIOUS_PREFIX) == [f"{base}/page/0"]
        assert _nav(second, NEXT_PREFIX) == [f"{base}/page/200"]

        last = await _browse(hass, f"{base}/page/200")
        assert len(_content(last)) == TOTAL_ITEMS - 200
        assert _nav(last, NEXT_PREFIX) == []
        coordinator.client.async_get_collection_items.assert_awaited_with(
            USER_ID, COLLECTION_ID, start_index=200, limit=BROWSE_PAGE_SIZE + 1
        )


class TestContainerApiPagingIssue448:
    """Acceptance 3: the API client sends StartIndex and Limit for container items."""

    @staticmethod
    def _client_with_capture() -> tuple[EmbyClient, MagicMock]:
        """Return a client whose HTTP session records each request."""
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.reason = "OK"
        mock_response.json = AsyncMock(return_value={"Items": []})
        mock_response.raise_for_status = MagicMock()
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        mock_session = MagicMock()
        mock_session.request = MagicMock(return_value=mock_response)
        mock_session.closed = False
        mock_session.close = AsyncMock()
        client = EmbyClient(host="emby.local", port=8096, api_key="test-key")
        return client, mock_session

    @pytest.mark.asyncio
    async def test_playlist_items_request_start_index_and_limit(self) -> None:
        """async_get_playlist_items sends StartIndex and Limit when paging."""
        client, mock_session = self._client_with_capture()
        with patch("aiohttp.ClientSession", return_value=mock_session):
            await client.async_get_playlist_items(
                "user-448", PLAYLIST_ID, start_index=100, limit=PAGE_SIZE
            )
        call_args = str(mock_session.request.call_args)
        assert "StartIndex=100" in call_args
        assert "Limit=100" in call_args
        await client.close()

    @pytest.mark.asyncio
    async def test_collection_items_request_start_index_and_limit(self) -> None:
        """async_get_collection_items sends StartIndex and Limit when paging."""
        client, mock_session = self._client_with_capture()
        with patch("aiohttp.ClientSession", return_value=mock_session):
            await client.async_get_collection_items(
                "user-448", COLLECTION_ID, start_index=200, limit=PAGE_SIZE
            )
        call_args = str(mock_session.request.call_args)
        assert "StartIndex=200" in call_args
        assert "Limit=100" in call_args
        await client.close()
