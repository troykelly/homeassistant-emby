"""Exercise the bounded profile library fetch contract through the real Emby client."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qsl, urlsplit

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import CONF_USER_ID
from custom_components.embymedia.exceptions import EmbyConnectionError, EmbyNotFoundError
from custom_components.embymedia.library_data import async_library_detail, async_library_page

USER = "profile"
LIB = "library"
SECRET = "https://private.invalid/?api_key=leaked"


def row(ident: str, kind: str = "Movie", **fields: object) -> dict[str, object]:
    return {"Id": ident, "Type": kind, "Name": "A & ß / ?", **fields}


def result(*rows: object, **fields: object) -> dict[str, object]:
    return {"Items": list(rows), **fields}


@pytest.fixture
def coordinator() -> MagicMock:
    coord = MagicMock()
    coord.config_entry.data = {CONF_USER_ID: USER}
    coord.client = EmbyClient("localhost", 8096, "fake")
    return coord


def library(kind: str = "movies", **fields: object) -> dict[str, object]:
    return result(row(LIB, "CollectionFolder", CollectionType=kind, **fields))


async def page(
    coordinator: MagicMock,
    view: str = "children",
    library_id: str | None = LIB,
    parent: str | None = None,
    genre: str | None = None,
    offset: int = 0,
    limit: int = 2,
) -> tuple[list[dict[str, object]], str, int | None, bool]:
    return await async_library_page(
        coordinator, USER, view, library_id, parent, genre, offset, limit
    )


def query(request: AsyncMock, index: int = -1) -> dict[str, str]:
    method, endpoint = request.await_args_list[index].args
    assert method == "GET"
    return dict(parse_qsl(urlsplit(endpoint).query))


async def test_views_are_paginated_and_rechecked(coordinator: MagicMock) -> None:
    libs = [row(str(i), "CollectionFolder") for i in range(4)]
    with patch.object(coordinator.client, "_request", AsyncMock(return_value=result(*libs))) as req:
        assert await page(coordinator, "libraries", None, offset=1) == (libs[1:3], "", 3, True)
        assert await page(coordinator, "libraries", None, offset=3) == (libs[3:], "", None, True)
        assert req.await_args_list[0].args == ("GET", "/Users/profile/Views")
        assert req.await_count == 2


async def test_children_bounded_sorted_and_profile_scoped(coordinator: MagicMock) -> None:
    movies = [row("m1"), row("m2"), row("m3")]
    with patch.object(
        coordinator.client, "_request", AsyncMock(side_effect=[library(), result(*movies)])
    ) as req:
        assert await page(coordinator, offset=3) == (movies[:2], "movies", 5, True)
        assert req.await_args.args[1].startswith("/Users/profile/Items?")
        args = query(req)
        assert args["ParentId"] == LIB
        assert args["Limit"] == "3" and args["StartIndex"] == "3"
        assert args["IncludeItemTypes"] == "Movie"
        assert args["SortBy"] == "SortName" and args["SortOrder"] == "Ascending"
        assert args["EnableUserData"] == "true"
        assert "Overview" in args["Fields"] and "ParentId" in args["Fields"]
        assert "Ids" not in args


@pytest.mark.parametrize(
    ("view", "types", "sort"),
    [
        ("recent", "Movie", "DateCreated"),
        ("continue_watching", "Movie,Episode,Video,MusicVideo", "DatePlayed"),
        ("continue_listening", "Audio,AudioBook", "DatePlayed"),
    ],
)
async def test_scoped_activity(coordinator: MagicMock, view: str, types: str, sort: str) -> None:
    kind = "audiobooks" if view == "continue_listening" else "movies"
    item = row(
        "track",
        "Audio" if kind == "audiobooks" else "Movie",
        UserData={"PlaybackPositionTicks": 123},
    )
    with patch.object(
        coordinator.client, "_request", AsyncMock(side_effect=[library(kind), result(item)])
    ) as req:
        assert await page(coordinator, view) == ([item], kind, None, True)
        args = query(req)
        assert args["ParentId"] == LIB and args["Recursive"] == "true"
        assert args["IncludeItemTypes"] == types
        assert args["SortBy"] == sort and args["SortOrder"] == "Descending"
        if view.startswith("continue"):
            assert args["Filters"] == "IsResumable"


async def test_detail_requires_exact_scoped_membership(coordinator: MagicMock) -> None:
    book = row(
        "track", "Audio", Chapters=[{"StartPositionTicks": 12}], ImageTags={"Primary": "tag"}
    )
    with patch.object(
        coordinator.client,
        "_request",
        AsyncMock(side_effect=[library("mixed", Name=" Audio books "), book, result(book)]),
    ) as req:
        assert await async_library_detail(coordinator, USER, LIB, "track") == (book, "audiobooks")
        assert req.await_args_list[1].args[1].split("?")[0] == "/Users/profile/Items/track"
        args = query(req)
        assert args["SearchTerm"] == book["Name"] and args["Recursive"] == "true"
        assert args["ParentId"] == LIB and args["IncludeItemTypes"] == "Audio"
        assert "Ids" not in args
    with (
        patch.object(
            coordinator.client,
            "_request",
            AsyncMock(side_effect=[library(), book, result(row("other", "Audio"))]),
        ),
        pytest.raises(ServiceValidationError),
    ):
        await async_library_detail(coordinator, USER, LIB, "track")


@pytest.mark.parametrize("scope", ["item", "container", "genre"])
async def test_hidden_ids_denied_before_browsing_descendants(
    coordinator: MagicMock, scope: str
) -> None:
    hint = row("private", "Series")
    replies = (
        [library("tvshows"), result()] if scope == "genre" else [library("tvshows"), hint, result()]
    )
    with patch.object(coordinator.client, "_request", AsyncMock(side_effect=replies)) as req:
        with pytest.raises(ServiceValidationError):
            if scope == "item":
                await async_library_detail(coordinator, USER, LIB, "private")
            elif scope == "container":
                await page(coordinator, parent="private")
            else:
                await page(coordinator, genre="private")
        assert len(req.await_args_list) <= 3


@pytest.mark.parametrize("detail", [False, True])
@pytest.mark.parametrize(
    "failure",
    [EmbyConnectionError(SECRET), EmbyNotFoundError(SECRET), {"Items": [None]}, {"Items": []}],
)
async def test_inaccessible_views_fail_safely(
    coordinator: MagicMock, detail: bool, failure: object
) -> None:
    with patch.object(coordinator.client, "_request", AsyncMock(side_effect=[failure])) as req:
        with pytest.raises(HomeAssistantError) as err:
            if detail:
                await async_library_detail(coordinator, USER, LIB, "item")
            else:
                await page(coordinator)
        assert SECRET not in str(err.value)
        assert req.await_count == 1


@pytest.mark.parametrize(
    ("parent_type", "child_type", "kind"),
    [
        ("Series", "Season", "tvshows"),
        ("Season", "Episode", "tvshows"),
        ("MusicAlbum", "Audio", "music"),
        ("Folder", "Audio", "audiobooks"),
    ],
)
async def test_children_navigation(
    coordinator: MagicMock, parent_type: str, child_type: str, kind: str
) -> None:
    parent = row("parent", parent_type)
    child = row("child", child_type, ParentId="parent")
    with patch.object(
        coordinator.client,
        "_request",
        AsyncMock(side_effect=[library(kind), parent, result(parent), result(child)]),
    ) as req:
        assert await page(coordinator, parent="parent") == ([child], kind, None, True)
        assert query(req, 2)["ParentId"] == LIB
        if parent_type == "MusicAlbum":
            assert query(req)["ParentId"] == LIB
            assert query(req)["AlbumIds"] == "parent"
        else:
            assert query(req)["ParentId"] == "parent"
        assert query(req)["SortBy"] == "ParentIndexNumber,IndexNumber,SortName"


@pytest.mark.parametrize(
    ("view", "parent"), [("children", None), ("artists", None), ("children", "artist")]
)
async def test_artists_and_artist_albums(
    coordinator: MagicMock, view: str, parent: str | None
) -> None:
    artist = row("artist", "MusicArtist")
    album = row("album", "MusicAlbum")
    responses = (
        [library("music"), artist, result(artist), result(album)]
        if parent
        else [library("music"), result(artist)]
    )
    with patch.object(coordinator.client, "_request", AsyncMock(side_effect=responses)) as req:
        assert await page(coordinator, view=view, parent=parent) == (
            [album if parent else artist],
            "music",
            None,
            True,
        )
        artist_index = 2 if parent else 1
        assert req.await_args_list[artist_index].args[1].startswith("/Artists?")
        assert query(req, artist_index)["UserId"] == USER
        assert query(req)["ParentId"] == LIB
        if parent:
            assert query(req)["ArtistIds"] == parent


@pytest.mark.parametrize(
    ("kind", "resource"),
    [("movies", "Genres"), ("music", "MusicGenres"), ("audiobooks", "MusicGenres")],
)
async def test_genres_and_genre_children(coordinator: MagicMock, kind: str, resource: str) -> None:
    genre = row("genre", "Genre" if resource == "Genres" else "MusicGenre")
    item = row("item", {"movies": "Movie", "music": "MusicAlbum", "audiobooks": "Audio"}[kind])
    with patch.object(
        coordinator.client, "_request", AsyncMock(side_effect=[library(kind), result(genre)])
    ) as req:
        assert await page(coordinator, view="genres") == ([genre], kind, None, True)
        assert req.await_args.args[1].startswith(f"/{resource}?")
        assert query(req)["UserId"] == USER and query(req)["ParentId"] == LIB
    with patch.object(
        coordinator.client,
        "_request",
        AsyncMock(side_effect=[library(kind), result(genre), result(item)]),
    ) as req:
        assert await page(coordinator, genre="genre") == ([item], kind, None, True)
        assert query(req)["GenreIds"] == "genre" and query(req)["ParentId"] == LIB


async def test_recommendations_scoped_dedup_and_paged(coordinator: MagicMock) -> None:
    first, second = row("one"), row("two")
    replies = [
        library(),
        [result(first, second), result(first, row("show", "Series"))],
        result(second),
    ]
    with patch.object(coordinator.client, "_request", AsyncMock(side_effect=replies)) as req:
        assert await page(coordinator, view="recommendations", offset=1, limit=1) == (
            [second],
            "movies",
            None,
            True,
        )
        assert req.await_args_list[1].args[1].startswith("/Movies/Recommendations?")
        assert query(req, 1)["ParentId"] == LIB and query(req, 1)["UserId"] == USER
        assert query(req)["SearchTerm"] == second["Name"]
    with patch.object(
        coordinator.client,
        "_request",
        AsyncMock(side_effect=[library(), [result(second)], result()]),
    ):
        assert await page(coordinator, view="recommendations") == ([], "movies", None, False)


@pytest.mark.parametrize("kind", ["music", "movies"])
async def test_recommendations_unsupported(coordinator: MagicMock, kind: str) -> None:
    with patch.object(
        coordinator.client,
        "_request",
        AsyncMock(side_effect=[library(kind), EmbyNotFoundError(SECRET)]),
    ) as req:
        assert await page(coordinator, view="recommendations") == ([], kind, None, False)
        assert req.await_count == (1 if kind == "music" else 2)


async def test_filtered_page_preserves_upstream_cursor(coordinator: MagicMock) -> None:
    item = row("book", "Audio")
    with patch.object(
        coordinator.client,
        "_request",
        AsyncMock(
            side_effect=[
                library("audiobooks"),
                result(item, row("ignored", "Playlist"), row("lookahead", "Folder")),
            ]
        ),
    ):
        assert await page(coordinator, offset=5) == ([item], "audiobooks", 7, True)


async def test_profile_changed_during_views(coordinator: MagicMock) -> None:
    async def request(*args: object) -> dict[str, object]:
        coordinator.config_entry.data = {CONF_USER_ID: "changed"}
        return library()

    with (
        patch.object(coordinator.client, "_request", AsyncMock(side_effect=request)),
        pytest.raises(HomeAssistantError, match="Unable to read"),
    ):
        await page(coordinator, "libraries", None)


@pytest.mark.parametrize(
    ("kind", "expected"),
    [("music", "Audio"), ("tvshows", "Episode"), ("audiobooks", "Audio,AudioBook")],
)
async def test_recent_media_not_just_containers(
    coordinator: MagicMock, kind: str, expected: str
) -> None:
    with patch.object(
        coordinator.client, "_request", AsyncMock(side_effect=[library(kind), result()])
    ) as req:
        assert await page(coordinator, "recent") == ([], kind, None, True)
        assert query(req)["Recursive"] == "true"
        assert query(req)["IncludeItemTypes"] == expected


@pytest.mark.parametrize(
    ("replies", "expected"),
    [
        ([result(row("bad/id", "CollectionFolder"))], HomeAssistantError),
        ([library(), result(*(row(str(i)) for i in range(4)))], HomeAssistantError),
        ([library(), row("item", "Playlist")], ServiceValidationError),
        ([library(), row("different")], ServiceValidationError),
        ([library(), {"bad": SECRET}], HomeAssistantError),
    ],
)
async def test_malformed_library_replies_do_not_leak(
    coordinator: MagicMock, replies: list[object], expected: type[HomeAssistantError]
) -> None:
    with (
        patch.object(coordinator.client, "_request", AsyncMock(side_effect=replies)),
        pytest.raises(expected) as err,
    ):
        if len(replies) > 1 and isinstance(replies[1], dict) and "Items" not in replies[1]:
            await async_library_detail(coordinator, USER, LIB, "item")
        else:
            await page(coordinator)
    assert SECRET not in str(err.value)


async def test_bad_and_non_container_requests(coordinator: MagicMock) -> None:
    with (
        patch.object(coordinator.client, "_request", AsyncMock(return_value=library())),
        pytest.raises(ServiceValidationError),
    ):
        await page(coordinator, library_id=None)
    movie = row("parent")
    with (
        patch.object(
            coordinator.client, "_request", AsyncMock(side_effect=[library(), movie, result(movie)])
        ),
        pytest.raises(ServiceValidationError),
    ):
        await page(coordinator, parent="parent")
    with (
        patch.object(
            coordinator.client, "_request", AsyncMock(side_effect=[library(), [{"Items": None}]])
        ),
        pytest.raises(HomeAssistantError),
    ):
        await page(coordinator, view="recommendations")
    with (
        patch.object(coordinator.client, "_request", AsyncMock(side_effect=[library(), {}])),
        pytest.raises(HomeAssistantError),
    ):
        await page(coordinator, view="recommendations")


async def test_lookup_never_scans_more_than_five_pages(coordinator: MagicMock) -> None:
    unrelated = result(*(row(str(i)) for i in range(50)))
    with (
        patch.object(
            coordinator.client,
            "_request",
            AsyncMock(side_effect=[library(), row("item"), *([unrelated] * 5)]),
        ) as req,
        pytest.raises(ServiceValidationError),
    ):
        await async_library_detail(coordinator, USER, LIB, "item")
    assert req.await_count == 7
    assert query(req)["StartIndex"] == "200"


@pytest.mark.parametrize("detail", [False, True])
async def test_entire_library_read_has_one_deadline(coordinator: MagicMock, detail: bool) -> None:
    async def request(*args: object, **kwargs: object) -> dict[str, object]:
        await asyncio.Event().wait()
        raise AssertionError("Unreachable")

    with (
        patch("custom_components.embymedia.library_data._READ_TIMEOUT", 0),
        patch.object(coordinator.client, "_request", AsyncMock(side_effect=request)),
        pytest.raises(HomeAssistantError, match=r"^Unable to read the Emby library$") as exc,
    ):
        if detail:
            await async_library_detail(coordinator, USER, LIB, "item")
        else:
            await page(coordinator)
    assert exc.value.__suppress_context__
