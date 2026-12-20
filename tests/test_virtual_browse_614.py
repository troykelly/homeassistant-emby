"""Profile-scoped Continue Watching and Favorites in both HA browsers (#614)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from homeassistant.components.media_player.browse_media import BrowseMedia
from homeassistant.components.media_player.errors import BrowseError
from homeassistant.components.media_source import MediaSourceItem, Unresolvable
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import CONF_USER_ID, DOMAIN
from custom_components.embymedia.exceptions import EmbyConnectionError
from custom_components.embymedia.media_player import EmbyMediaPlayer
from custom_components.embymedia.media_source import EmbyMediaSource
from tests.test_browse_recovery_596 import OTHER, _browse_ws
from tests.test_browse_recovery_596 import coordinator as coordinator
from tests.test_media_source_profile_340 import USER_A, USER_B


@pytest.fixture
def browse_coordinator(request: pytest.FixtureRequest) -> MagicMock:
    """Reuse the no-player entry fixture."""
    return request.getfixturevalue(coordinator.__name__)


@pytest.fixture(params=["source", "player"])
def browser(
    request: pytest.FixtureRequest, hass: HomeAssistant, browse_coordinator: MagicMock
) -> _Browser:
    """Browse the same entry through either HA adapter."""
    return _Browser(str(request.param), hass, browse_coordinator)


class _Browser:
    def __init__(self, kind: str, hass: HomeAssistant, browse_coordinator: MagicMock) -> None:
        self.source = kind == "source"
        self.hass = hass
        self.coordinator = browse_coordinator
        self.player = EmbyMediaPlayer(browse_coordinator, "fixture-device")
        self.player.hass = hass
        self.media_source = EmbyMediaSource(hass)

    def route(self, kind: str | None = None, offset: int | None = None) -> str | None:
        if self.source:
            root = self.coordinator.server_id
            return (
                root
                if kind is None
                else f"{root}/{kind}" + ("" if offset is None else f"/page/{offset}")
            )
        return kind if offset is None else f"page:{offset}:{kind}"

    async def browse(self, route: str | None) -> BrowseMedia:
        if self.source:
            return await self.media_source.async_browse_media(
                MediaSourceItem(self.hass, DOMAIN, route, None)
            )
        return await self.player.async_browse_media(media_content_id=route)

    def identifier(self, node: BrowseMedia) -> str | None:
        if self.source:
            assert node.media_content_id is not None
            return node.media_content_id.removeprefix(f"media-source://{DOMAIN}/")
        return node.media_content_id


@pytest.mark.parametrize(
    ("kind", "title"), [("resume", "Continue Watching"), ("favorites", "Favorites")]
)
async def test_virtual_folders_page_and_use_current_profile(
    browser: _Browser, kind: str, title: str
) -> None:
    """Walk exactly three pages and return by the native previous tile after a profile change."""
    entry = browser.coordinator
    signed_thumbnail = "/api/emby/image/fixture-server/movie-0/Primary?authSig=fixture"
    entry.get_image_url.return_value = signed_thumbnail
    root = await browser.browse(browser.route())
    assert root.children is not None
    assert [node.title for node in root.children] == [
        "Movies",
        "Continue Watching",
        "Favorites",
        *(["Audio & subtitles"] if browser.source else []),
    ]
    folder = next(node for node in root.children if node.title == title)
    assert folder.can_expand and not folder.can_play
    route = browser.identifier(folder)
    assert route == browser.route(kind)
    api = entry.client.async_get_items
    api.assert_not_awaited()

    for offset, profile, count, continuation in (
        (0, USER_A, 100, ["Next page"]),
        (100, USER_B, 100, ["Previous page", "Next page"]),
        (200, USER_B, 5, ["Previous page"]),
        (100, USER_B, 100, ["Previous page", "Next page"]),
    ):
        rows = [
            {
                "Id": f"movie-{i}",
                "Name": f"{profile}-{i}",
                "Type": "Movie",
                "ImageTags": {"Primary": "cover-tag"},
            }
            for i in range(offset, offset + count)
        ]
        before = api.await_count
        api.return_value = {"Items": rows, "TotalRecordCount": 205}
        page = await browser.browse(route)
        assert browser.identifier(page) == route
        assert page.title == title and page.can_expand and not page.can_play
        assert api.await_count == before + 1
        args, kwargs = api.await_args
        assert args == (profile,)
        assert kwargs["start_index"] == offset
        assert kwargs["limit"] == 100
        assert kwargs["recursive"] is True
        assert "parent_id" not in kwargs
        assert kwargs["filters"] == ("IsResumable" if kind == "resume" else "IsFavorite")
        assert kwargs["sort_by"] == ("DatePlayed" if kind == "resume" else "SortName")
        assert kwargs["sort_order"] == ("Descending" if kind == "resume" else "Ascending")
        assert page.children is not None
        media, links = page.children[:count], page.children[count:]
        assert [node.title for node in media] == [row["Name"] for row in rows]
        assert all(node.can_play and not node.can_expand for node in media)
        assert all(node.thumbnail == signed_thumbnail for node in media)
        assert browser.identifier(media[0]) == (
            f"fixture-server/movie/movie-{offset}" if browser.source else f"item:movie-{offset}"
        )
        assert [node.title for node in links] == continuation
        assert all(node.can_expand and not node.can_play for node in links)
        route = browser.identifier(links[-1])
        assert route == browser.route(kind, offset + (100 if offset < 200 else -100))
        if offset == 0:
            browser.hass.config_entries.async_update_entry(
                entry.config_entry, data={CONF_USER_ID: USER_B}
            )

    assert entry.client.async_get_users.await_count == 5
    entry.get_session.assert_not_called()
    entry.client.async_play_items.assert_not_called()


async def test_favorites_series_opens_and_empty_is_not_error(browser: _Browser) -> None:
    """Keep Series expandable and Episode playable, with ordinary item identifiers."""
    api = browser.coordinator.client
    api.async_get_items.return_value = {
        "Items": [
            {"Id": "series", "Name": "A show", "Type": "Series"},
            {"Id": "episode", "Name": "An episode", "Type": "Episode"},
        ]
    }
    result = await browser.browse(browser.route("favorites"))
    assert result.children is not None
    show, episode = result.children
    assert show.can_expand and not show.can_play and show.thumbnail is None
    assert episode.can_play and not episode.can_expand
    assert browser.identifier(episode) == (
        "fixture-server/episode/episode" if browser.source else "item:episode"
    )
    api.async_get_seasons = AsyncMock(return_value=[])
    assert (await browser.browse(browser.identifier(show))).children == []
    api.async_get_seasons.assert_awaited_once_with(USER_A, "series")
    api.async_get_items.return_value = {"Items": []}
    assert (await browser.browse(browser.route("resume"))).children == []
    result = await browser.browse(browser.route("favorites", 100))
    assert result.children is not None
    [previous] = result.children
    assert previous.title == "Previous page"
    assert (await browser.browse(browser.identifier(previous))).children == []


async def test_favorites_folder_opens_and_unsupported_row_is_inert(browser: _Browser) -> None:
    """Open a favorite Folder via its ordinary route, without a playback request."""
    client = browser.coordinator.client
    client.async_get_items.side_effect = [
        {
            "Items": [
                {"Id": "home-videos", "Name": "Home videos", "Type": "Folder"},
                {"Id": "photo", "Name": "Photo", "Type": "Photo"},
                {"Id": "unknown", "Name": "Unknown", "Type": "UnsupportedType"},
            ]
        },
        {"Items": [{"Id": "clip", "Name": "Clip", "Type": "Video"}]},
    ]
    favorites = await browser.browse(browser.route("favorites"))
    assert favorites.children is not None
    folder, photo, unknown = favorites.children
    assert folder.can_expand and not folder.can_play
    assert all(not node.can_expand and not node.can_play for node in (photo, unknown))
    route = browser.identifier(folder)
    assert route == (
        "fixture-server/folder/home-videos" if browser.source else "library:home-videos"
    )
    contents = await browser.browse(route)
    assert contents.children is not None
    [clip] = contents.children
    assert clip.can_play and not clip.can_expand
    assert browser.identifier(clip) == (
        "fixture-server/video/clip" if browser.source else "item:clip"
    )
    client.async_get_items.assert_awaited_with(
        USER_A, parent_id="home-videos", limit=100, start_index=0
    )
    client.async_get_playback_info.assert_not_called()
    client.async_play_items.assert_not_called()
    browser.coordinator.get_session.assert_not_called()


async def test_virtual_browse_failures_do_not_leak_or_use_disabled_profile(
    browser: _Browser,
) -> None:
    """Reverify every continuation and fail closed without a fallback."""
    client = browser.coordinator.client
    client.async_get_items.side_effect = EmbyConnectionError("private upstream detail")
    with pytest.raises(BrowseError, match="Could not browse Emby media") as error:
        await browser.browse(browser.route("favorites"))
    assert "private" not in str(error.value)
    client.async_get_items.reset_mock()
    client.async_get_users.return_value = [{"Id": USER_A, "Policy": {"IsDisabled": True}}, OTHER]
    with pytest.raises(BrowseError, match="profile is missing or disabled"):
        await browser.browse(browser.route("favorites", 100))
    client.async_get_items.assert_not_awaited()


@pytest.mark.parametrize("change_while", ["verifying", "fetching"])
async def test_virtual_browse_discards_in_flight_old_profile(
    browser: _Browser, change_while: str
) -> None:
    """Do not query or return data for a profile changed during an awaited request."""
    entry = browser.coordinator
    previous_users = entry.client.async_get_users.return_value

    def change_profile() -> None:
        browser.hass.config_entries.async_update_entry(
            entry.config_entry, data={CONF_USER_ID: USER_B}
        )

    async def verify(*, coalesce: bool) -> list[dict[str, object]]:
        assert coalesce is True
        change_profile()
        return previous_users

    async def fetch(*args: object, **kwargs: object) -> dict[str, object]:
        change_profile()
        return {"Items": []}

    if change_while == "verifying":
        entry.client.async_get_users.side_effect = verify
    else:
        entry.client.async_get_items.side_effect = fetch

    with pytest.raises(BrowseError, match="Could not browse Emby media"):
        await browser.browse(browser.route("resume", 100))
    assert entry.client.async_get_items.await_count == int(change_while == "fetching")


@pytest.mark.parametrize(
    ("source_route", "player_route"),
    [
        ("resume/extra", "resume:extra"),
        ("favorites/page/no", "page:no:favorites"),
        ("resume/page/1", "page:1:resume"),
        ("favorites/page/100/more", "page:100:favorites:more"),
    ],
)
async def test_invalid_virtual_routes_do_not_fetch_items(
    browser: _Browser, source_route: str, player_route: str
) -> None:
    """Reject malformed virtual routes without touching the Emby item API."""
    route = f"fixture-server/{source_route}" if browser.source else player_route
    with pytest.raises(BrowseError, match="Unknown Emby media folder"):
        await browser.browse(route)
    browser.coordinator.client.async_get_items.assert_not_awaited()


async def test_virtual_directories_cannot_be_played(browser: _Browser) -> None:
    """Never resolve a virtual route as if it held an Emby item ID."""
    browser.coordinator.get_session.return_value = MagicMock(session_id="fixture-session")
    for offset in (None, 100):
        route = browser.route("favorites", offset)
        assert route is not None
        if browser.source:
            with pytest.raises(Unresolvable, match="not playable"):
                await browser.media_source.async_resolve_media(
                    MediaSourceItem(browser.hass, DOMAIN, route, None)
                )
        else:
            with pytest.raises(HomeAssistantError, match="not playable"):
                await browser.player.async_play_media("video", route)
    browser.coordinator.client.async_get_playback_info.assert_not_called()
    browser.coordinator.client.async_play_items.assert_not_called()


async def test_headless_virtual_route_in_stock_ha_media(
    hass: HomeAssistant, browse_coordinator: MagicMock
) -> None:
    """Exercise the HA global media-source command with no Emby players."""
    browse_coordinator.client.async_get_items.return_value = {
        "Items": [{"Id": "native", "Name": "A Film", "Type": "Movie"}]
    }
    result = await _browse_ws(hass, "/fixture-server/resume")
    result.send_error.assert_not_called()
    [movie] = result.send_result.call_args.args[1]["children"]
    assert movie["media_content_id"] == "media-source://embymedia/fixture-server/movie/native"
    assert movie["can_play"] is True
    browse_coordinator.get_session.assert_not_called()


@pytest.mark.parametrize("item_filter", ["IsResumable", "IsFavorite"])
async def test_virtual_query_sends_scoped_filter_and_pagination(item_filter: str) -> None:
    """Apply the profile filter server-side before paging."""
    client = EmbyClient("emby.local", 8096, "key")
    with patch.object(client, "_request", new_callable=AsyncMock) as request:
        request.return_value = {"Items": [], "TotalRecordCount": 0}
        result = await client.async_get_items(
            USER_A, recursive=True, start_index=100, filters=item_filter
        )
        assert result == request.return_value
    endpoint = request.await_args.args[1]
    assert urlsplit(endpoint).path == f"/Users/{USER_A}/Items"
    assert parse_qs(urlsplit(endpoint).query) == {
        "Filters": [item_filter],
        "Recursive": ["true"],
        "StartIndex": ["100"],
        "Limit": ["100"],
        "SortBy": ["SortName"],
        "SortOrder": ["Ascending"],
    }


async def test_virtual_folders_use_native_ha_language(browser: _Browser) -> None:
    """Use the same translations for directory tiles and their opened pages."""
    browser.hass.config.language = "de"
    root = await browser.browse(browser.route())
    assert root.children is not None
    assert [node.title for node in root.children] == [
        "Movies",
        "Weiterschauen",
        "Favoriten",
        *(["Ton & Untertitel"] if browser.source else []),
    ]
    for node in root.children[-2:]:
        page = await browser.browse(browser.identifier(node))
        assert page.title == node.title


@pytest.mark.parametrize(
    "row",
    [
        {"Name": "private upstream detail", "Type": "Movie"},
        {"Id": "private upstream detail", "Name": "Title", "Type": None},
        {"Id": "movie", "Name": "Title", "Type": "Movie", "ImageTags": []},
    ],
)
async def test_invalid_virtual_item_response_is_a_safe_error(
    browser: _Browser, row: dict[str, object]
) -> None:
    """An invalid result is a failed browse, not an empty or partially rendered page."""
    browser.coordinator.client.async_get_items.return_value = {"Items": [row]}
    with pytest.raises(BrowseError, match="Could not browse Emby media") as error:
        await browser.browse(browser.route("favorites"))
    assert "private" not in str(error.value)


@pytest.mark.parametrize(
    ("kind", "menu", "title", "item_type", "library", "collection"),
    [
        ("allmovies", "movielibrary", "All Movies", "Movie", "movies", "movies"),
        ("allseries", "tvlibrary", "All Series", "Series", "shows", "tvshows"),
    ],
)
async def test_flat_library_pages(
    browser: _Browser,
    kind: str,
    menu: str,
    title: str,
    item_type: str,
    library: str,
    collection: str,
) -> None:
    """Preserve category routes and use a single recursive, sorted item page."""
    entry = browser.coordinator
    entry.client.async_get_user_views.return_value = [
        {"Id": library, "Name": "Library", "CollectionType": collection},
        {"Id": "another", "Name": "Other library", "CollectionType": collection},
    ]
    signed_thumbnail = "/api/emby/image/fixture-server/item/Primary?authSig=fixture"
    entry.get_image_url.return_value = signed_thumbnail
    root = await browser.browse(browser.route())
    assert root.children is not None
    separator = "/" if browser.source else ":"
    assert browser.identifier(root.children[0]) == browser.route(f"{menu}{separator}{library}")
    menu_node = await browser.browse(browser.identifier(root.children[0]))
    assert menu_node.children is not None
    folder = next(node for node in menu_node.children if node.title == title)
    assert folder.can_expand and not folder.can_play
    route = browser.identifier(folder)
    base = f"{kind}{separator}{library}"
    assert route == browser.route(base)
    assert browser.route(f"{'movieaz' if kind == 'allmovies' else 'tvaz'}{separator}{library}") in [
        browser.identifier(node) for node in menu_node.children
    ]
    api = entry.client.async_get_items
    api.assert_not_awaited()
    for offset, profile, count, links in (
        (0, USER_A, 100, ["Next page"]),
        (100, USER_B, 2, ["Previous page"]),
        (0, USER_B, 0, []),
    ):
        rows = [
            {
                "Id": f"item-{i}",
                "Name": f"Title {i:03}",
                "Type": item_type,
                "ImageTags": {"Primary": "tag"} if i % 2 == 0 else {},
            }
            for i in range(offset, offset + count)
        ]
        api.return_value = {"Items": rows, "TotalRecordCount": 102 if count else 0}
        before = api.await_count
        page = await browser.browse(route)
        assert browser.identifier(page) == route
        assert page.title == title and page.can_expand and not page.can_play
        assert api.await_count == before + 1
        api.assert_awaited_with(
            profile,
            parent_id=library,
            include_item_types=item_type,
            sort_by="SortName",
            sort_order="Ascending",
            limit=100,
            start_index=offset,
            recursive=True,
        )
        assert page.children is not None
        media, navigation = page.children[:count], page.children[count:]
        assert [node.title for node in media] == [row["Name"] for row in rows]
        for i, node in enumerate(media, offset):
            assert node.thumbnail == (signed_thumbnail if i % 2 == 0 else None)
            assert node.can_play == (item_type == "Movie")
            assert node.can_expand == (item_type == "Series")
            assert browser.identifier(node) == (
                f"fixture-server/{item_type.lower()}/item-{i}"
                if browser.source
                else f"{'item' if item_type == 'Movie' else 'series'}:item-{i}"
            )
        assert [node.title for node in navigation] == links
        assert all(node.can_expand and not node.can_play for node in navigation)
        if navigation:
            route = browser.identifier(navigation[-1])
            assert route == browser.route(base, 100 if offset == 0 else 0)
        if offset == 0 and count:
            browser.hass.config_entries.async_update_entry(
                entry.config_entry, data={CONF_USER_ID: USER_B}
            )
    entry.get_session.assert_not_called()
    entry.client.async_play_items.assert_not_called()


@pytest.mark.parametrize("suffix", ["", "/movies/page/no", "/movies/page/1", "/movies/extra"])
async def test_flat_invalid_route(browser: _Browser, suffix: str) -> None:
    """Do not reinterpret a malformed page as the first page."""
    if browser.source:
        route = f"fixture-server/allmovies{suffix}"
    elif suffix.startswith("/movies/page/"):
        route = f"page:{suffix.rsplit('/', 1)[1]}:allmovies:movies"
    else:
        route = "allmovies" + suffix.replace("/", ":")
    with pytest.raises(BrowseError, match="Unknown Emby media folder"):
        await browser.browse(route)
    browser.coordinator.client.async_get_items.assert_not_awaited()


async def test_flat_scope_and_playback_guards(browser: _Browser) -> None:
    """A stale library or wrong library type cannot yield a flat page or play."""
    base = "allmovies/movies" if browser.source else "allmovies:movies"
    entry = browser.coordinator
    entry.client.async_get_user_views.return_value = [
        {"Id": "movies", "Name": "Shows", "CollectionType": "tvshows"}
    ]
    with pytest.raises(BrowseError, match="Could not browse Emby media"):
        await browser.browse(browser.route(base))
    entry.client.async_get_items.assert_not_awaited()
    entry.get_session.return_value = MagicMock(session_id="fixture-session")
    for offset in (None, 100):
        route = browser.route(base, offset)
        assert route is not None
        if browser.source:
            with pytest.raises(Unresolvable, match="not playable"):
                await browser.media_source.async_resolve_media(
                    MediaSourceItem(browser.hass, DOMAIN, route, None)
                )
        else:
            with pytest.raises(HomeAssistantError, match="not playable"):
                await browser.player.async_play_media("video", route)
    entry.client.async_play_items.assert_not_called()


async def test_headless_flat_route_in_stock_ha_media(
    hass: HomeAssistant, browse_coordinator: MagicMock
) -> None:
    """The global Media command opens the new view without an active player."""
    browse_coordinator.client.async_get_items.return_value = {
        "Items": [{"Id": "native", "Name": "A Film", "Type": "Movie"}]
    }
    result = await _browse_ws(hass, "/fixture-server/allmovies/movies")
    result.send_error.assert_not_called()
    [movie] = result.send_result.call_args.args[1]["children"]
    assert movie["media_content_id"] == "media-source://embymedia/fixture-server/movie/native"
    assert movie["can_play"] is True
    browse_coordinator.get_session.assert_not_called()


@pytest.mark.parametrize("step", ["users", "views", "items"])
async def test_flat_profile_race(browser: _Browser, step: str) -> None:
    """Never return an old-profile page after profile verification or library lookup."""
    entry = browser.coordinator
    client = entry.client
    api = {
        "users": client.async_get_users,
        "views": client.async_get_user_views,
        "items": client.async_get_items,
    }[step]
    value = api.return_value

    async def change(*args: object, **kwargs: object) -> object:
        browser.hass.config_entries.async_update_entry(
            entry.config_entry, data={CONF_USER_ID: USER_B}
        )
        return value

    api.side_effect = change
    route = browser.route("allmovies/movies" if browser.source else "allmovies:movies", 100)
    with pytest.raises(BrowseError, match="Could not browse Emby media"):
        await browser.browse(route)
    assert client.async_get_items.await_count == int(step == "items")
    entry.get_session.assert_not_called()


async def test_flat_rejects_wrong_type_and_disabled_profile(browser: _Browser) -> None:
    """An episode is not a movie, and a disabled profile cannot fetch a page."""
    client = browser.coordinator.client
    route = browser.route("allmovies/movies" if browser.source else "allmovies:movies")
    client.async_get_items.return_value = {
        "Items": [{"Id": "ep", "Name": "Episode", "Type": "Episode"}]
    }
    with pytest.raises(BrowseError, match="Could not browse Emby media"):
        await browser.browse(route)
    client.async_get_items.reset_mock()
    client.async_get_users.return_value = [{"Id": USER_A, "Policy": {"IsDisabled": True}}]
    with pytest.raises(BrowseError, match="profile is missing or disabled"):
        await browser.browse(route)
    client.async_get_items.assert_not_awaited()


async def test_flat_titles_translated(browser: _Browser) -> None:
    """Directory labels and opened pages retain the same native translation."""
    browser.hass.config.language = "de"
    menu = browser.route("movielibrary/movies" if browser.source else "movielibrary:movies")
    result = await browser.browse(menu)
    assert result.children is not None
    folder = next(node for node in result.children if node.title == "Alle Filme")
    page = await browser.browse(browser.identifier(folder))
    assert page.title == "Alle Filme"
    assert page.children == []
