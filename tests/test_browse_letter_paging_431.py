"""Tests for issue #431: album and artist letter views, folder and season paths page past 100 items.

Every test drives the public browse path (EmbyMediaSource.async_browse_media)
against a mocked Emby client that honours StartIndex and Limit over a set of
250 items, the way the real /Users/{id}/Items endpoint does.

Acceptance criteria:
1. A 250-item album letter view and a 250-item artist letter view show page 1
   (100 items) plus a next-page node carrying StartIndex 100; following the
   next nodes reaches all 250 items in 3 pages; the last page has no next node.
2. A 250-item folder path and a 250-item season path page the same way.
3. A short page ends paging with no navigation nodes.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.media_source import MediaSourceItem
from homeassistant.core import HomeAssistant

from custom_components.embymedia.const import CONF_USER_ID, DOMAIN
from custom_components.embymedia.media_source import EmbyMediaSource
from tests.ha_test_support import MockConfigEntry

SERVER_ID = "test-server-id-12345"
USER_ID = "user-a"
LIBRARY_ID = "lib-music"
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


def _make_paged_coordinator(
    entry: MockConfigEntry, item_type: str, total: int = TOTAL_ITEMS
) -> MagicMock:
    """Build a coordinator whose client serves `total` items with real paging."""
    all_items = [
        {"Id": f"item-{n}", "Name": f"Item {n:03d}", "Type": item_type} for n in range(total)
    ]

    async def _get_items(user_id: str, **kwargs: object) -> dict[str, object]:
        # Mirror api.async_get_items: Limit defaults to 100 and is always sent.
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


async def _walk_all_pages(hass: HomeAssistant, identifier: str) -> tuple[list[str], int]:
    """Follow next nodes from `identifier`; return (all titles, page count)."""
    titles: list[str] = []
    pages = 0
    current = identifier
    while True:
        pages += 1
        page_titles, next_nodes, _ = _split(await _browse(hass, current))
        titles.extend(page_titles)
        if not next_nodes:
            return titles, pages
        current = next_nodes[0]


def _start_indexes(coordinator: MagicMock) -> list[int]:
    """Return the StartIndex of every async_get_items call, in call order."""
    return [
        int(str(call.kwargs["start_index"]))
        for call in coordinator.client.async_get_items.call_args_list
    ]


ALBUM_LETTER = f"{SERVER_ID}/musicalbumletter/{LIBRARY_ID}/A"
ARTIST_LETTER = f"{SERVER_ID}/musicartistletter/{LIBRARY_ID}/A"
FOLDER = f"{SERVER_ID}/folder/folder-1"
SEASON = f"{SERVER_ID}/season/season-1"


class TestAlbumLetterPaging431:
    """Acceptance 1: the 250-item album letter view pages past 100 items."""

    @pytest.mark.asyncio
    async def test_first_page_has_100_items_and_next_node_with_start_index_100(
        self, hass: HomeAssistant
    ) -> None:
        """Page 1 shows 100 albums and a next node carrying StartIndex 100."""
        coordinator = _make_paged_coordinator(_make_entry(hass), "MusicAlbum")

        titles, nexts, previous = _split(await _browse(hass, ALBUM_LETTER))

        assert len(titles) == PAGE_SIZE
        assert nexts == [f"{SERVER_ID}/musicalbumletter/{LIBRARY_ID}/A/page/100"]
        assert previous == []
        coordinator.client.async_get_items.assert_called_with(
            USER_ID,
            parent_id=LIBRARY_ID,
            include_item_types="MusicAlbum",
            recursive=True,
            name_starts_with="A",
            limit=PAGE_SIZE,
            start_index=0,
        )

    @pytest.mark.asyncio
    async def test_next_node_returns_items_101_to_200_with_previous_node(
        self, hass: HomeAssistant
    ) -> None:
        """Following the next node requests StartIndex 100 and shows a previous node."""
        coordinator = _make_paged_coordinator(_make_entry(hass), "MusicAlbum")

        _, nexts, _ = _split(await _browse(hass, ALBUM_LETTER))
        titles, next_nodes, previous = _split(await _browse(hass, nexts[0]))

        assert titles[0] == "Item 100"
        assert titles[-1] == "Item 199"
        assert next_nodes == [f"{SERVER_ID}/musicalbumletter/{LIBRARY_ID}/A/page/200"]
        assert previous == [f"{ALBUM_LETTER}/page/0"]
        assert coordinator.client.async_get_items.call_args.kwargs["start_index"] == 100

    @pytest.mark.asyncio
    async def test_following_next_nodes_reaches_whole_set_in_three_pages(
        self, hass: HomeAssistant
    ) -> None:
        """Walking next nodes yields all 250 distinct albums in 3 pages."""
        coordinator = _make_paged_coordinator(_make_entry(hass), "MusicAlbum")

        titles, pages = await _walk_all_pages(hass, ALBUM_LETTER)

        assert pages == 3
        assert len(titles) == TOTAL_ITEMS
        assert len(set(titles)) == TOTAL_ITEMS
        assert _start_indexes(coordinator) == [0, 100, 200]

    @pytest.mark.asyncio
    async def test_last_page_returns_remainder_with_no_next_node(self, hass: HomeAssistant) -> None:
        """The final page holds the remaining 50 albums and no next node."""
        _make_paged_coordinator(_make_entry(hass), "MusicAlbum")

        titles, next_nodes, previous = _split(
            await _browse(hass, f"{SERVER_ID}/musicalbumletter/{LIBRARY_ID}/A/page/200")
        )

        assert len(titles) == 50
        assert titles[0] == "Item 200"
        assert next_nodes == []
        assert previous == [f"{SERVER_ID}/musicalbumletter/{LIBRARY_ID}/A/page/100"]


class TestArtistLetterPaging431:
    """Acceptance 1: the 250-item artist letter view pages past 100 items."""

    @pytest.mark.asyncio
    async def test_following_next_nodes_reaches_whole_set_in_three_pages(
        self, hass: HomeAssistant
    ) -> None:
        """Walking next nodes yields all 250 distinct artists in 3 pages."""
        coordinator = _make_paged_coordinator(_make_entry(hass), "MusicArtist")

        titles, pages = await _walk_all_pages(hass, ARTIST_LETTER)

        assert pages == 3
        assert len(titles) == TOTAL_ITEMS
        assert len(set(titles)) == TOTAL_ITEMS
        assert _start_indexes(coordinator) == [0, 100, 200]

    @pytest.mark.asyncio
    async def test_first_page_next_node_carries_start_index_100(self, hass: HomeAssistant) -> None:
        """Page 1 shows 100 artists and a next node with StartIndex 100."""
        coordinator = _make_paged_coordinator(_make_entry(hass), "MusicArtist")

        titles, nexts, previous = _split(await _browse(hass, ARTIST_LETTER))

        assert len(titles) == PAGE_SIZE
        assert nexts == [f"{SERVER_ID}/musicartistletter/{LIBRARY_ID}/A/page/100"]
        assert previous == []
        coordinator.client.async_get_items.assert_called_with(
            USER_ID,
            parent_id=LIBRARY_ID,
            include_item_types="MusicArtist",
            recursive=True,
            name_starts_with="A",
            limit=PAGE_SIZE,
            start_index=0,
        )


class TestFolderAndSeasonPaging431:
    """Acceptance 2: folder and season paths page past 100 items."""

    @pytest.mark.asyncio
    async def test_folder_walks_whole_set_in_three_pages(self, hass: HomeAssistant) -> None:
        """The folder path pages: 250 items arrive over 3 pages with StartIndex 0/100/200."""
        coordinator = _make_paged_coordinator(_make_entry(hass), "Folder")

        titles, pages = await _walk_all_pages(hass, FOLDER)

        assert pages == 3
        assert len(set(titles)) == TOTAL_ITEMS
        assert _start_indexes(coordinator) == [0, 100, 200]
        coordinator.client.async_get_items.assert_called_with(
            USER_ID,
            parent_id="folder-1",
            limit=PAGE_SIZE,
            start_index=200,
        )

    @pytest.mark.asyncio
    async def test_folder_first_page_next_node_uses_folder_identifier(
        self, hass: HomeAssistant
    ) -> None:
        """The folder next node reuses the folder identifier with a page marker."""
        _make_paged_coordinator(_make_entry(hass), "Folder")

        titles, nexts, previous = _split(await _browse(hass, FOLDER))

        assert len(titles) == PAGE_SIZE
        assert nexts == [f"{SERVER_ID}/folder/folder-1/page/100"]
        assert previous == []

    @pytest.mark.asyncio
    async def test_season_walks_whole_set_in_three_pages(self, hass: HomeAssistant) -> None:
        """The season path pages: 250 episodes arrive over 3 pages."""
        coordinator = _make_paged_coordinator(_make_entry(hass), "Episode")

        titles, pages = await _walk_all_pages(hass, SEASON)

        assert pages == 3
        assert len(set(titles)) == TOTAL_ITEMS
        assert _start_indexes(coordinator) == [0, 100, 200]

    @pytest.mark.asyncio
    async def test_short_folder_page_ends_paging(self, hass: HomeAssistant) -> None:
        """A folder shorter than one page has no navigation nodes."""
        coordinator = _make_paged_coordinator(_make_entry(hass), "Folder", total=40)

        titles, nexts, previous = _split(await _browse(hass, FOLDER))

        assert len(titles) == 40
        assert nexts == []
        assert previous == []
        assert coordinator.client.async_get_items.await_count == 1


ALBUM = f"{SERVER_ID}/album/album-1"


class TestAlbumFallThroughPaging431:
    """Review finding (#431): an album can exceed 100 tracks, so it pages like folder.

    Deliberate contract change: the album fall-through now sends Limit=100 and
    StartIndex, and emits next and previous nodes. It no longer makes the
    unbounded call.
    """

    @pytest.mark.asyncio
    async def test_album_first_page_uses_paged_call_and_next_node(
        self, hass: HomeAssistant
    ) -> None:
        """Opening an album sends Limit=100 and StartIndex=0 and offers a next node."""
        coordinator = _make_paged_coordinator(_make_entry(hass), "Audio")

        titles, nexts, previous = _split(await _browse(hass, ALBUM))

        assert len(titles) == PAGE_SIZE
        assert titles[0] == "Item 000"
        assert titles[-1] == "Item 099"
        assert nexts == [f"{SERVER_ID}/album/album-1/page/100"]
        assert previous == []
        coordinator.client.async_get_items.assert_called_once_with(
            USER_ID, parent_id="album-1", limit=PAGE_SIZE, start_index=0
        )

    @pytest.mark.asyncio
    async def test_album_walks_whole_250_track_set_in_three_pages(
        self, hass: HomeAssistant
    ) -> None:
        """Following album next nodes yields all 250 tracks in 3 paged calls."""
        coordinator = _make_paged_coordinator(_make_entry(hass), "Audio")

        titles, pages = await _walk_all_pages(hass, ALBUM)

        assert pages == 3
        assert len(set(titles)) == TOTAL_ITEMS
        assert _start_indexes(coordinator) == [0, 100, 200]


class TestOtherFallThroughUnchanged431:
    """Non-paged fall-through types keep the original unbounded call (issue #431)."""

    @pytest.mark.asyncio
    async def test_other_type_keeps_unbounded_call_and_no_nav_nodes(
        self, hass: HomeAssistant
    ) -> None:
        """A person (non-paged) type sends no Limit or StartIndex and has no nav nodes."""
        coordinator = _make_paged_coordinator(_make_entry(hass), "Audio")

        titles, nexts, previous = _split(await _browse(hass, f"{SERVER_ID}/person/p-1"))

        # The unbounded call sends no Limit or StartIndex; the client default applies.
        assert len(titles) == PAGE_SIZE
        assert nexts == []
        assert previous == []
        coordinator.client.async_get_items.assert_called_once_with(USER_ID, parent_id="p-1")
