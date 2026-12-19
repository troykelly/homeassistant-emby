"""Regression coverage for bounded native Emby browse pages (#597)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from homeassistant.components.media_player.errors import BrowseError
from homeassistant.components.media_source import MediaSourceItem, Unresolvable
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import (
    CONF_USER_ID,
    DOMAIN,
    EmbyBrowseItem,
    EmbyItemsResponse,
)
from custom_components.embymedia.media_player import EmbyMediaPlayer
from custom_components.embymedia.media_source import EmbyMediaSource
from tests.test_browse_recovery_596 import OTHER
from tests.test_browse_recovery_596 import coordinator as coordinator
from tests.test_media_source_profile_340 import USER_A, USER_B


@pytest.fixture(name="browse_coordinator")
def _browse_coordinator(request: pytest.FixtureRequest) -> MagicMock:
    """Reuse the #596 no-player fixture."""
    return request.getfixturevalue(coordinator.__name__)


def _rows(start: int, limit: int, item_type: str) -> list[EmbyBrowseItem]:
    """Use display names that differ from the numeric sort names."""
    return [
        {"Id": f"id-{i}", "Name": f"Display title {i}", "Type": item_type}
        for i in range(start, min(start + limit, 205))
    ]


@pytest.mark.parametrize(
    ("route", "item_type", "filters"),
    [
        ("library:lib", "Folder", {}),
        ("album:lib", "Audio", {"include_item_types": "Audio"}),
        ("season:series:lib", "Episode", {"include_item_types": "Episode"}),
        ("movieazletter:lib:#", "Movie", {"name_less_than": "A"}),
        ("tvazletter:lib:#", "Series", {"name_less_than": "A"}),
        ("movieazletter:lib:A", "Movie", {"name_starts_with": "A"}),
        ("tvazletter:lib:B", "Series", {"name_starts_with": "B"}),
        ("movieyearitems:lib:2024", "Movie", {"years": "2024"}),
        ("tvyearitems:lib:2024", "Series", {"years": "2024"}),
        ("moviedecadeitems:lib:2020", "Movie", {"years": ",".join(map(str, range(2020, 2030)))}),
        ("tvdecadeitems:lib:2020", "Series", {"years": ",".join(map(str, range(2020, 2030)))}),
        ("moviegenreitems:lib:genre", "Movie", {"genre_ids": "genre"}),
        ("tvgenreitems:lib:genre", "Series", {"genre_ids": "genre"}),
        ("moviestudioitems:lib:studio", "Movie", {"studio_ids": "studio"}),
        ("tvstudioitems:lib:studio", "Series", {"studio_ids": "studio"}),
        ("moviecollection:lib", "BoxSet", {}),
        ("person:lib:actor", "Movie,Series", {"person_ids": "actor"}),
        ("movietag:lib:tag", "Movie", {"tag_ids": "tag"}),
        ("musicartistletter:lib:A", "MusicArtist", {"name_starts_with": "A"}),
        ("musicalbumletter:lib:A", "MusicAlbum", {"name_starts_with": "A"}),
        ("musicartistletter:lib:#", "MusicArtist", {"name_less_than": "A"}),
        ("musicalbumletter:lib:#", "MusicAlbum", {"name_less_than": "A"}),
        ("musicplaylists:lib", "Playlist", {}),
        ("musicgenre:lib:genre", "MusicAlbum", {"genre_ids": "genre"}),
    ],
)
async def test_player_walks_three_pages_without_prefetch(
    hass: HomeAssistant,
    browse_coordinator: MagicMock,
    route: str,
    item_type: str,
    filters: dict[str, str],
) -> None:
    """Preserve the old first-page ID and the scope on each continuation."""

    async def fetch(
        user_id: str, *, limit: int, start_index: int, **query: object
    ) -> EmbyItemsResponse:
        assert limit == 100
        assert user_id == (USER_A if start_index == 0 else USER_B)
        expected: dict[str, object] = {"parent_id": "lib", **filters}
        if item_type not in {"Folder", "Audio", "Episode"}:
            expected.update(include_item_types=item_type, recursive=True)
        assert query == expected
        return {
            "Items": _rows(start_index, limit, item_type.split(",")[0]),
            "TotalRecordCount": 205,
            "StartIndex": start_index,
        }

    api = browse_coordinator.client.async_get_items
    api.side_effect = fetch
    player = EmbyMediaPlayer(browse_coordinator, "fixture-device")
    first_id = route
    for call_count, (offset, count, titles) in enumerate(
        [
            (0, 100, ["Next page"]),
            (100, 100, ["Previous page", "Next page"]),
            (200, 5, ["Previous page"]),
        ],
        1,
    ):
        page = await player.async_browse_media(media_content_id=route)
        assert page.media_content_id == route
        if offset:
            assert not page.can_play
        assert api.await_count == call_count
        assert api.call_args.kwargs["start_index"] == offset
        assert page.children is not None
        assert [node.title for node in page.children[:count]] == [
            f"Display title {i}" for i in range(offset, offset + count)
        ]
        nav = page.children[count:]
        assert [node.title for node in nav] == titles
        assert len({node.media_content_id for node in page.children}) == len(page.children)
        assert all(node.can_expand and not node.can_play for node in nav)
        if offset == 100:
            assert nav[0].media_content_id == f"page:0:{first_id}"
        if offset < 200:
            route = nav[-1].media_content_id
            assert route is not None
        if offset == 0:
            hass.config_entries.async_update_entry(
                browse_coordinator.config_entry, data={CONF_USER_ID: USER_B}
            )
    assert browse_coordinator.client.async_get_users.await_count == 3
    assert browse_coordinator.client.async_get_users.return_value[-1] == OTHER


@pytest.mark.parametrize("route", ["playlist", "collection"])
async def test_player_pages_existing_container_route(
    browse_coordinator: MagicMock, route: str
) -> None:
    """Bound list-only endpoints to a single page with one lookahead row."""
    fetch = AsyncMock(
        side_effect=[_rows(0, 101, "Movie"), _rows(100, 101, "Movie"), _rows(200, 101, "Movie")]
    )
    setattr(browse_coordinator.client, f"async_get_{route}_items", fetch)
    player = EmbyMediaPlayer(browse_coordinator, "fixture-device")
    media_id = f"{route}:lib"
    for call_count, (offset, child_count) in enumerate(((0, 101), (100, 102), (200, 6)), 1):
        page = await player.async_browse_media(media_content_id=media_id)
        assert page.children is not None and len(page.children) == child_count
        assert fetch.await_count == call_count
        fetch.assert_awaited_with(USER_A, "lib", start_index=offset, limit=101)
        if offset:
            assert not page.can_play
        if offset < 200:
            media_id = page.children[-1].media_content_id


@pytest.mark.parametrize(
    ("kind", "item_type"),
    [
        ("movieazletter", "Movie"),
        ("tvazletter", "Series"),
        ("musicartistletter", "MusicArtist"),
        ("musicalbumletter", "MusicAlbum"),
    ],
)
async def test_source_keeps_partition_in_native_media_pages(
    hass: HomeAssistant, browse_coordinator: MagicMock, kind: str, item_type: str
) -> None:
    """Follow the actual source IDs and do not post-filter the returned sort partition."""
    source = EmbyMediaSource(hass)
    route = f"{browse_coordinator.server_id}/{kind}/lib/#"
    api = browse_coordinator.client.async_get_items
    for offset in (0, 100, 200):
        api.return_value = {"Items": _rows(offset, 100, item_type), "TotalRecordCount": 205}
        page = await source.async_browse_media(MediaSourceItem(hass, DOMAIN, route, None))
        assert page.identifier == route
        api.assert_awaited_with(
            USER_A,
            parent_id="lib",
            include_item_types=item_type,
            recursive=True,
            name_less_than="A",
            limit=100,
            start_index=offset,
        )
        assert page.children is not None
        count = min(100, 205 - offset)
        assert [node.title for node in page.children[:count]] == [
            f"Display title {i}" for i in range(offset, offset + count)
        ]
        nav = page.children[count:]
        if offset < 200:
            route = nav[-1].identifier
            assert route is not None
        assert len(nav) == (2 if offset == 100 else 1)
    assert api.await_count == 3


@pytest.mark.parametrize(
    ("item_type", "filters", "param", "value"),
    [
        ("Movie", {"name_less_than": "A"}, "NameLessThan", "A"),
        ("Series", {"name_less_than": "A"}, "NameLessThan", "A"),
        ("MusicArtist", {"name_less_than": "A"}, "NameLessThan", "A"),
        ("MusicAlbum", {"name_less_than": "A"}, "NameLessThan", "A"),
        ("Movie,Series", {"person_ids": "actor"}, "PersonIds", "actor"),
        ("Movie", {"tag_ids": "tag"}, "TagIds", "tag"),
    ],
)
async def test_emby_items_request_filters_before_paging(
    item_type: str, filters: dict[str, str], param: str, value: str
) -> None:
    """Send the tested partition to Emby, not a literal hash prefix."""
    client = EmbyClient("emby.local", 8096, "key")
    with patch.object(client, "_request", new_callable=AsyncMock) as request:
        request.return_value = {"Items": []}
        await client.async_get_items(
            USER_A,
            parent_id="lib",
            include_item_types=item_type,
            recursive=True,
            start_index=100,
            **filters,
        )
    endpoint = request.call_args.args[1]
    assert urlsplit(endpoint).path == f"/Users/{USER_A}/Items"
    assert parse_qs(urlsplit(endpoint).query) == {
        "ParentId": ["lib"],
        "IncludeItemTypes": [item_type],
        "Recursive": ["true"],
        param: [value],
        "Limit": ["100"],
        "StartIndex": ["100"],
        "SortBy": ["SortName"],
        "SortOrder": ["Ascending"],
    }


@pytest.mark.parametrize(
    "identifier",
    [
        "page",
        "page:-100:library:lib",
        "page:1:library:lib",
        "page:999999999999:library:lib",
        "page:100:movieazletter::#",
        "page:100:movieazletter:lib:",
        "page:100:library:lib:extra",
        "page:100:movielibrary:lib",
        "page:100:library",
    ],
)
async def test_invalid_player_page_never_fetches_items(
    browse_coordinator: MagicMock, identifier: str
) -> None:
    """Reject malformed or unsupported continuation routes before any item query."""
    player = EmbyMediaPlayer(browse_coordinator, "fixture-device")
    with pytest.raises(BrowseError, match="Unknown Emby media folder"):
        await player.async_browse_media(media_content_id=identifier)
    browse_coordinator.client.async_get_items.assert_not_awaited()


async def test_navigation_cannot_play(hass: HomeAssistant, browse_coordinator: MagicMock) -> None:
    """Navigation IDs cannot become item, playlist, or playback-info IDs."""
    player = EmbyMediaPlayer(browse_coordinator, "fixture-device")
    browse_coordinator.get_session.return_value = MagicMock()
    with pytest.raises(HomeAssistantError):
        await player.async_play_media("video", "page:100:library:lib")
    source = EmbyMediaSource(hass)
    for offset in (0, 100):
        with pytest.raises(Unresolvable):
            await source.async_resolve_media(
                MediaSourceItem(
                    hass, DOMAIN, f"{browse_coordinator.server_id}/playlist/lib/page/{offset}", None
                )
            )
    browse_coordinator.client.async_play_items.assert_not_called()
    browse_coordinator.client.async_get_playback_info.assert_not_called()


@pytest.mark.parametrize(
    "route",
    [
        "library/lib/page/7",
        "library/lib/page/2147483700",
        "movieaz/lib/page/100",
        "library/lib/page/" + "1" * 5000,
    ],
)
async def test_invalid_source_page_never_fetches_items(
    hass: HomeAssistant, browse_coordinator: MagicMock, route: str
) -> None:
    """Do not turn an invalid continuation into an item query or a category menu."""
    source = EmbyMediaSource(hass)
    with pytest.raises(BrowseError, match="Unknown Emby media folder"):
        await source.async_browse_media(
            MediaSourceItem(hass, DOMAIN, f"{browse_coordinator.server_id}/{route}", None)
        )
    browse_coordinator.client.async_get_items.assert_not_awaited()


async def test_player_unknown_total_does_not_prefetch_and_previous_is_routable(
    browse_coordinator: MagicMock,
) -> None:
    """A full page with no count can have an empty continuation and a usable Previous."""
    client = browse_coordinator.client
    client.async_get_items.side_effect = [
        {"Items": _rows(0, 100, "Folder")},
        {"Items": []},
        {"Items": []},
    ]
    player = EmbyMediaPlayer(browse_coordinator, "fixture-device")
    first = await player.async_browse_media(media_content_id="library:lib")
    assert client.async_get_items.await_count == 1
    assert first.children and first.children[-1].title == "Next page"
    empty = await player.async_browse_media(media_content_id=first.children[-1].media_content_id)
    assert empty.children and [node.title for node in empty.children] == ["Previous page"]
    await player.async_browse_media(media_content_id=empty.children[0].media_content_id)
    assert [call.kwargs["start_index"] for call in client.async_get_items.await_args_list] == [
        0,
        100,
        0,
    ]


async def test_page_titles_use_native_ha_language(
    hass: HomeAssistant, browse_coordinator: MagicMock
) -> None:
    """Both adapters return localized labels with their regular HA media nodes."""
    hass.config.language = "fr"
    hass.config.components.add(DOMAIN)
    browse_coordinator.client.async_get_items.return_value = {
        "Items": _rows(100, 100, "Folder"),
        "TotalRecordCount": 205,
    }
    player = EmbyMediaPlayer(browse_coordinator, "fixture-device")
    player.hass = hass
    entity_page = await player.async_browse_media(media_content_id="page:100:library:lib")
    source_page = await EmbyMediaSource(hass).async_browse_media(
        MediaSourceItem(hass, DOMAIN, f"{browse_coordinator.server_id}/library/lib/page/100", None)
    )
    for page in (entity_page, source_page):
        assert page.children is not None
        assert [node.title for node in page.children[-2:]] == ["Page précédente", "Page suivante"]


def test_page_translation_parity() -> None:
    """Ship both page labels in each existing locale."""
    directory = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
    for file in (directory / "strings.json", *sorted((directory / "translations").glob("*.json"))):
        common = json.loads(file.read_text())["common"]
        assert common["browse_previous_page"] and common["browse_next_page"]
