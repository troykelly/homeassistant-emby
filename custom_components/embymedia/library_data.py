"""Bounded, profile-scoped Emby library queries for server device actions."""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Final

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .browse import require_current_browse_profile
from .exceptions import EmbyError, EmbyNotFoundError, EmbyServerError
from .library_metadata import collection_type

if TYPE_CHECKING:
    from .api import EmbyClient
    from .coordinator import EmbyDataUpdateCoordinator

_ID: Final = re.compile(r"[A-Za-z0-9_-]{1,128}")
_VISIBLE: Final = (
    "Folder",
    "Video",
    "Movie",
    "MusicVideo",
    "Series",
    "Season",
    "Episode",
    "Audio",
    "AudioBook",
    "Book",
    "MusicAlbum",
    "MusicArtist",
    "BoxSet",
    "Photo",
    "PhotoAlbum",
    "Trailer",
)
_FIELDS: Final = "Overview,ParentId,Genres,People,DateCreated,ChildCount"
_READ_TIMEOUT: Final = 10
_ROOT_TYPES: Final = {
    "movies": "Movie",
    "tvshows": "Series",
    "music": "MusicArtist",
}
_ORDERED: Final = {"MusicAlbum", "Season", "Series", "Folder", "AudioBook"}
_WATCH_TYPES: Final = "Movie,Episode,Video,MusicVideo"
_LISTEN_TYPES: Final = "Audio,AudioBook"
_LOOKUP_LIMIT: Final = 50
_LOOKUP_PAGES: Final = 5
_MAX_OFFSET: Final = 100_000
_UNAVAILABLE: Final = "The requested Emby library or item is not available to this profile"
_FAILED: Final = "Unable to read the Emby library"


def _row(value: object) -> dict[str, object]:
    """Check the identity fields consumed by these queries."""
    if isinstance(value, dict):
        ident, name, kind = value.get("Id"), value.get("Name"), value.get("Type")
        if (
            isinstance(ident, str)
            and _ID.fullmatch(ident)
            and isinstance(name, str)
            and isinstance(kind, str)
        ):
            return value
    raise EmbyServerError("Invalid Emby library row")


def _rows(response: object, limit: int) -> list[dict[str, object]]:
    """Require a bounded QueryResult, not an implicit empty response."""
    items = response.get("Items") if isinstance(response, dict) else None
    if not isinstance(items, list) or len(items) > limit:
        raise EmbyServerError("Invalid Emby library result")
    return [_row(item) for item in items]


async def _async_views(client: EmbyClient, user_id: str) -> list[dict[str, object]]:
    return [_row(item) for item in await client.async_get_user_views(user_id)]


def _find(rows: list[dict[str, object]], ident: str) -> dict[str, object]:
    matches = [row for row in rows if row["Id"] == ident]
    if len(matches) != 1:
        raise ServiceValidationError(_UNAVAILABLE)
    return matches[0]


async def _async_query(
    client: EmbyClient,
    user_id: str,
    library_id: str,
    resource: str,
    offset: int,
    limit: int,
    **params: str,
) -> list[dict[str, object]]:
    return _rows(
        await client.async_get_library_data(
            user_id,
            resource,
            {
                "ParentId": library_id,
                "StartIndex": str(offset),
                "Limit": str(limit),
                "SortBy": "SortName",
                "SortOrder": "Ascending",
                "EnableImages": "true",
                "EnableUserData": "true",
                **params,
            },
        ),
        limit,
    )


async def _async_scoped_match(
    client: EmbyClient,
    user_id: str,
    library_id: str,
    hint: dict[str, object],
    *,
    detail: bool = False,
) -> dict[str, object]:
    """Verify exact ID and type in an actual scoped query, never with Ids."""
    name = str(hint["Name"])
    kind = str(hint["Type"])
    if kind not in _VISIBLE or not name.strip() or len(name) > 512:
        raise ServiceValidationError(_UNAVAILABLE)
    resource = "Artists" if kind == "MusicArtist" else "Items"
    for page in range(_LOOKUP_PAGES):
        rows = await _async_query(
            client,
            user_id,
            library_id,
            resource,
            page * _LOOKUP_LIMIT,
            _LOOKUP_LIMIT,
            Recursive="true",
            SearchTerm=name,
            IncludeItemTypes=kind,
            Fields=f"{_FIELDS},Chapters" if detail else "ParentId",
        )
        for row in rows:
            if (row["Id"], row["Type"]) == (hint["Id"], kind):
                return row
        if len(rows) < _LOOKUP_LIMIT:
            break
    raise ServiceValidationError(_UNAVAILABLE)


async def _async_member(
    client: EmbyClient, user_id: str, library_id: str, item_id: str, *, detail: bool = False
) -> dict[str, object]:
    # Emby may return an item not visible to the profile by direct ID. This
    # endpoint supplies a search hint, not an authorization decision.
    hint = _row(
        await client.async_get_library_data(
            user_id, "Items", {"Fields": "ParentId"}, item_id=item_id
        )
    )
    if hint["Id"] != item_id:
        raise ServiceValidationError(_UNAVAILABLE)
    return await _async_scoped_match(client, user_id, library_id, hint, detail=detail)


async def _async_check_genre(
    client: EmbyClient, user_id: str, library_id: str, resource: str, genre_id: str
) -> None:
    for page in range(_LOOKUP_PAGES):
        rows = await _async_query(
            client,
            user_id,
            library_id,
            resource,
            page * _LOOKUP_LIMIT,
            _LOOKUP_LIMIT,
            Recursive="true",
        )
        if any(row["Id"] == genre_id and row["Type"] in ("Genre", "MusicGenre") for row in rows):
            return
        if len(rows) < _LOOKUP_LIMIT:
            break
    raise ServiceValidationError(_UNAVAILABLE)


async def _async_recommendations(
    client: EmbyClient, user_id: str, library_id: str, offset: int, limit: int
) -> list[dict[str, object]]:
    # No server-side pagination; request a bounded recommendation window.
    response = await client.async_get_library_data(
        user_id,
        "Recommendations",
        {
            "ParentId": library_id,
            "CategoryLimit": "5",
            "ItemLimit": "20",
            "EnableUserData": "true",
        },
    )
    if not isinstance(response, list) or len(response) > 5:
        raise EmbyServerError("Invalid Emby recommendations")
    unique: dict[object, dict[str, object]] = {}
    for category in response:
        for row in _rows(category, 20):
            if row["Type"] == "Movie":
                unique.setdefault(row["Id"], row)
    rows = []
    for row in list(unique.values())[offset : offset + limit]:
        await _async_scoped_match(client, user_id, library_id, row)
        rows.append(row)
    return rows


async def _async_page_rows(
    client: EmbyClient,
    user_id: str,
    view: str,
    library_id: str,
    kind: str,
    parent_id: str | None,
    genre_id: str | None,
    offset: int,
    limit: int,
) -> tuple[list[dict[str, object]], bool] | None:
    if view == "recommendations":
        if kind != "movies":
            return None
        try:
            rows = await _async_recommendations(client, user_id, library_id, offset, limit + 1)
            return rows[:limit], len(rows) > limit
        except (EmbyNotFoundError, ServiceValidationError):
            return None

    genres = "MusicGenres" if kind in ("music", "audiobooks") else "Genres"
    if view == "genres":
        rows = await _async_query(
            client, user_id, library_id, genres, offset, limit + 1, Recursive="true"
        )
        return [row for row in rows[:limit] if row["Type"] in ("Genre", "MusicGenre")], len(
            rows
        ) > limit

    if view == "artists" or (
        view == "children" and parent_id in (None, library_id) and not genre_id and kind == "music"
    ):
        rows = await _async_query(
            client,
            user_id,
            library_id,
            "Artists",
            offset,
            limit + 1,
            Recursive="true",
            Fields=_FIELDS,
        )
        return [row for row in rows[:limit] if row["Type"] == "MusicArtist"], len(rows) > limit

    params = {"Fields": _FIELDS}
    types = _ROOT_TYPES.get(kind)
    if view in ("recent", "continue_watching", "continue_listening"):
        params.update(Recursive="true", SortBy="DateCreated", SortOrder="Descending")
        if view != "recent":
            params.update(SortBy="DatePlayed", Filters="IsResumable")
            types = _WATCH_TYPES if view == "continue_watching" else _LISTEN_TYPES
        else:
            types = {
                "movies": "Movie",
                "tvshows": "Episode",
                "music": "Audio",
                "audiobooks": _LISTEN_TYPES,
            }.get(kind)
    elif genre_id:
        await _async_check_genre(client, user_id, library_id, genres, genre_id)
        params.update(Recursive="true", GenreIds=genre_id)
        if kind == "music":
            types = "MusicAlbum"
    elif parent_id and parent_id != library_id:
        parent = await _async_member(client, user_id, library_id, parent_id)
        parent_type = str(parent["Type"])
        types = None
        if parent_type in _ORDERED:
            params["SortBy"] = "ParentIndexNumber,IndexNumber,SortName"
        if parent_type == "MusicArtist":
            params.update(Recursive="true", ArtistIds=parent_id)
            types = "MusicAlbum"
        elif parent_type == "MusicAlbum":
            params.update(Recursive="true", AlbumIds=parent_id)
            types = _LISTEN_TYPES
        elif parent_type in (
            "Series",
            "Season",
            "Folder",
            "AudioBook",
            "PhotoAlbum",
        ):
            library_id = parent_id
            types = {"Series": "Season", "Season": "Episode"}.get(parent_type)
        else:
            raise ServiceValidationError(_UNAVAILABLE)
    elif kind in ("movies", "tvshows"):
        params["Recursive"] = "true"

    if types:
        params["IncludeItemTypes"] = types
    rows = await _async_query(client, user_id, library_id, "Items", offset, limit + 1, **params)
    allowed = types.split(",") if types else _VISIBLE
    # Emby can ignore a type filter for some virtual parents. Never expose
    # playlist/foreign types even if returned; advance by the upstream page.
    return [row for row in rows[:limit] if row["Type"] in allowed], len(rows) > limit


async def async_library_page(
    coordinator: EmbyDataUpdateCoordinator,
    user_id: str,
    view: str,
    library_id: str | None,
    parent_id: str | None,
    genre_id: str | None,
    offset: int,
    limit: int,
) -> tuple[list[dict[str, object]], str, int | None, bool]:
    """Read one page of catalogue rows for the configured Emby profile."""
    try:
        async with asyncio.timeout(_READ_TIMEOUT):
            require_current_browse_profile(coordinator, user_id)
            views = await _async_views(coordinator.client, user_id)
            next_offset = offset + limit if offset + limit <= _MAX_OFFSET else None
            if view == "libraries":
                require_current_browse_profile(coordinator, user_id)
                if len(views) <= offset + limit:
                    next_offset = None
                return views[offset : offset + limit], "", next_offset, True
            if library_id is None:
                raise ServiceValidationError(_UNAVAILABLE)
            kind = collection_type(_find(views, library_id))
            page = await _async_page_rows(
                coordinator.client,
                user_id,
                view,
                library_id,
                kind,
                parent_id,
                genre_id,
                offset,
                limit,
            )
            require_current_browse_profile(coordinator, user_id)
            if page is None:
                return [], kind, None, False
            rows, has_next = page
            return rows, kind, next_offset if has_next else None, True
    except EmbyNotFoundError:
        raise ServiceValidationError(_UNAVAILABLE) from None
    except (EmbyError, TimeoutError):
        raise HomeAssistantError(_FAILED) from None


async def async_library_detail(
    coordinator: EmbyDataUpdateCoordinator, user_id: str, library_id: str, item_id: str
) -> tuple[dict[str, object], str]:
    """Read detail only after the item is found within a visible library."""
    try:
        async with asyncio.timeout(_READ_TIMEOUT):
            require_current_browse_profile(coordinator, user_id)
            library = _find(await _async_views(coordinator.client, user_id), library_id)
            item = await _async_member(
                coordinator.client, user_id, library_id, item_id, detail=True
            )
            require_current_browse_profile(coordinator, user_id)
            return item, collection_type(library)
    except EmbyNotFoundError:
        raise ServiceValidationError(_UNAVAILABLE) from None
    except (EmbyError, TimeoutError):
        raise HomeAssistantError(_FAILED) from None
