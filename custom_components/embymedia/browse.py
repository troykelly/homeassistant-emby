"""Media browsing utilities for Emby integration."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal, TypedDict

from homeassistant.components.media_player import MediaClass
from homeassistant.components.media_player.browse_media import SearchMediaQuery
from homeassistant.components.media_player.errors import BrowseError
from homeassistant.helpers.translation import async_get_translations

from .const import DOMAIN, get_configured_user_id
from .exceptions import EmbyError, EmbyServerError

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .const import EmbyItemsResponse
    from .coordinator import EmbyDataUpdateCoordinator


BROWSE_PAGE_SIZE = 100
# Emby's StartIndex is a signed 32-bit integer.
MAX_BROWSE_OFFSET = 2_147_483_647
PLAYER_PAGE_ROUTE = "page"

_BROWSE_LABELS: Final[dict[str, str]] = {
    "albums": "Albums",
    "albums_partition": "Albums - {partition}",
    "album": "Album",
    "artist": "Artist",
    "artists": "Artists",
    "artists_partition": "Artists - {partition}",
    "audio": "Audio",
    "channel": "Channel",
    "collection": "Collection",
    "collections": "Collections",
    "decade": "Decade",
    "episode": "Episode",
    "filmography": "Filmography",
    "folder": "Folder",
    "genre": "Genre",
    "genres": "Genres",
    "library": "Library",
    "live_tv": "Live TV",
    "movie": "Movie",
    "movies": "Movies",
    "movies_by_genre": "Movies by Genre",
    "movies_by_studio": "Movies by Studio",
    "movies_by_tag": "Movies by Tag",
    "movies_library": "Movies Library",
    "movies_partition": "Movies - {partition}",
    "music_library": "Music Library",
    "music_video": "Music Video",
    "people": "People",
    "person": "Person",
    "playlist": "Playlist",
    "playlists": "Playlists",
    "season": "Season",
    "series": "Series",
    "studio": "Studio",
    "tags": "Tags",
    "track": "Track",
    "trailer": "Trailer",
    "tv_by_genre": "TV Shows by Genre",
    "tv_by_studio": "TV Shows by Studio",
    "tv_library": "TV Shows Library",
    "tv_partition": "TV Shows - {partition}",
    "tv_shows": "TV Shows",
    "unknown": "Unknown",
    "video": "Video",
    "year": "Year",
}


async def _async_browse_translations(hass: HomeAssistant | None) -> dict[str, str]:
    """Use HA's configured language and translation cache for both browsers."""
    if hass is None:
        return {}
    return await async_get_translations(hass, hass.config.language, "common", {DOMAIN})


def _browse_label(translations: dict[str, str], key: str, fallback: str) -> str:
    """Look up an integration-owned label by key, never by display text."""
    return translations.get(f"component.{DOMAIN}.common.browse_{key}", fallback)


async def async_browse_labels(hass: HomeAssistant | None) -> dict[str, str]:
    """Load labels once for an entire category menu."""
    translations = await _async_browse_translations(hass)
    return {key: _browse_label(translations, key, label) for key, label in _BROWSE_LABELS.items()}


async def async_browse_title(hass: HomeAssistant | None, key: str, **fields: str) -> str:
    """Translate a generated route title and interpolate any partition argument."""
    translations = await _async_browse_translations(hass)
    fallback = _BROWSE_LABELS[key]
    try:
        return _browse_label(translations, key, fallback).format(**fields)
    except (KeyError, IndexError, ValueError, AttributeError):
        # A malformed runtime translation must not make the route unavailable.
        return fallback.format(**fields)


@dataclass(frozen=True, slots=True)
class VirtualFolder:
    """Query and label for a profile-owned virtual folder."""

    label: str
    item_filter: Literal["IsResumable", "IsFavorite"]
    sort_by: str
    sort_order: str
    item_types: str | None = None


VIRTUAL_FOLDERS: dict[str, VirtualFolder] = {
    "resume": VirtualFolder(
        "Continue Watching", "IsResumable", "DatePlayed", "Descending", "Movie,Episode,Video"
    ),
    "favorites": VirtualFolder("Favorites", "IsFavorite", "SortName", "Ascending"),
}


@dataclass(frozen=True, slots=True)
class FlatLibraryFolder:
    """A virtual view within a single matching library."""

    label: str
    item_type: str
    collection_type: str


FLAT_LIBRARY_FOLDERS = {
    "allmovies": FlatLibraryFolder("All Movies", "Movie", "movies"),
    "allseries": FlatLibraryFolder("All Series", "Series", "tvshows"),
}


async def async_flat_library_title(hass: HomeAssistant | None, kind: str) -> str:
    """Translate the flat view's label without changing its route."""
    return _browse_label(
        await _async_browse_translations(hass), kind, FLAT_LIBRARY_FOLDERS[kind].label
    )


async def async_flat_library_page(
    coordinator: EmbyDataUpdateCoordinator,
    user_id: str,
    kind: str,
    library_id: str,
    start_index: int,
) -> EmbyItemsResponse:
    """Fetch a bounded alphabetical page in a library visible to this profile."""
    folder = FLAT_LIBRARY_FOLDERS[kind]
    require_current_browse_profile(coordinator, user_id)
    views = await coordinator.client.async_get_user_views(user_id)
    if not any(
        view.get("Id") == library_id and view.get("CollectionType") == folder.collection_type
        for view in views
    ):
        raise EmbyServerError("Library is unavailable for the selected profile")
    require_current_browse_profile(coordinator, user_id)
    result = await coordinator.client.async_get_items(
        user_id,
        parent_id=library_id,
        include_item_types=folder.item_type,
        sort_by="SortName",
        sort_order="Ascending",
        limit=BROWSE_PAGE_SIZE,
        start_index=start_index,
        recursive=True,
    )
    _validate_virtual_folder_items(result)
    if any(item["Type"] != folder.item_type for item in result["Items"]):
        raise EmbyServerError("Unexpected flat library item type")
    return result


async def async_virtual_folder_titles(hass: HomeAssistant | None) -> dict[str, str]:
    """Translate titles, but never the identifiers used by either browser."""
    translations = await _async_browse_translations(hass)
    return {
        kind: _browse_label(translations, kind, folder.label)
        for kind, folder in VIRTUAL_FOLDERS.items()
    }


async def async_virtual_folder_page(
    coordinator: EmbyDataUpdateCoordinator, user_id: str, kind: str, start_index: int
) -> EmbyItemsResponse:
    """Fetch only this page for the profile verified by the browse adapter."""
    folder = VIRTUAL_FOLDERS[kind]
    require_current_browse_profile(coordinator, user_id)
    result = await coordinator.client.async_get_items(
        user_id,
        include_item_types=folder.item_types,
        sort_by=folder.sort_by,
        sort_order=folder.sort_order,
        limit=BROWSE_PAGE_SIZE,
        start_index=start_index,
        recursive=True,
        filters=folder.item_filter,
    )
    _validate_virtual_folder_items(result)
    return result


def _validate_virtual_folder_items(result: EmbyItemsResponse) -> None:
    """Reject malformed rows before rendering any virtual folder page."""
    for item in result["Items"]:
        if any(
            not isinstance(item.get(key), str) or not item[key] for key in ("Id", "Name", "Type")
        ):
            raise EmbyServerError("Invalid virtual folder item")
        image_tags = item.get("ImageTags", {})
        if not isinstance(image_tags, dict) or any(
            not isinstance(tag, str) for tag in image_tags.values()
        ):
            raise EmbyServerError("Invalid virtual folder artwork metadata")


def require_current_browse_profile(coordinator: EmbyDataUpdateCoordinator, user_id: str) -> None:
    """Do not use a verified profile after it changes during a browse."""
    if get_configured_user_id(coordinator.config_entry) != user_id:
        raise EmbyServerError("Emby browsing profile changed during a browse request")


def parse_browse_offset(value: str) -> int:
    """Read one bounded, nonnegative, page-aligned Emby StartIndex."""
    if len(value) > 10 or not value.isascii() or not value.isdecimal():
        raise ValueError("Invalid browse offset")
    offset = int(value)
    if offset > MAX_BROWSE_OFFSET or offset % BROWSE_PAGE_SIZE:
        raise ValueError("Invalid browse offset")
    return offset


def letter_filter(letter: str) -> dict[str, str]:
    """Use Emby's sort partition before applying the limit or offset."""
    return {"name_less_than": "A"} if letter == "#" else {"name_starts_with": letter}


def has_next_page(items: Sequence[object], total: object, start_index: int) -> bool:
    """Stop on short pages and use a usable total without a lookahead request."""
    if len(items) < BROWSE_PAGE_SIZE:
        return False
    if isinstance(total, bool) or not isinstance(total, int) or total <= 0:
        return True
    return start_index + len(items) < total


async def async_page_links(
    hass: HomeAssistant | None, start_index: int, has_more: bool
) -> list[tuple[int, str]]:
    """Get the bounded offsets and native labels for existing page links."""
    links = []
    if start_index:
        links.append((start_index - BROWSE_PAGE_SIZE, "previous", "Previous page"))
    if has_more and start_index + BROWSE_PAGE_SIZE <= MAX_BROWSE_OFFSET:
        links.append((start_index + BROWSE_PAGE_SIZE, "next", "Next page"))
    if not links:
        return []
    translations = await _async_browse_translations(hass)
    return [
        (offset, _browse_label(translations, f"{direction}_page", fallback))
        for offset, direction, fallback in links
    ]


_RECONFIGURE = (
    "Go to Settings → Devices & services → Emby Media. In integration settings, not Media, "
    "open the server entry menu → Reconfigure and choose an available profile."
)
_PROFILE_UNVERIFIED = (
    "Could not verify the Emby browsing profile. The profile may still exist. "
    "Check the server connection. Go back and open this Emby server again."
)
type BrowseErrorKey = Literal[
    "browse_profile_absent",
    "browse_profile_unavailable",
    "browse_profile_unverified",
    "browse_request_failed",
    "browse_server_unavailable",
    "browse_unknown_folder",
]

_BROWSE_ERRORS: dict[BrowseErrorKey, str] = {
    "browse_profile_absent": f"No Emby browsing profile is configured. {_RECONFIGURE}",
    "browse_profile_unavailable": f"The selected Emby profile is missing or disabled. {_RECONFIGURE}",
    "browse_profile_unverified": _PROFILE_UNVERIFIED,
    "browse_request_failed": "Could not browse Emby media. Check that the Emby server is available and try again.",
    "browse_server_unavailable": "The Emby server is unavailable. Reopen the Emby source and try again.",
    "browse_unknown_folder": "Unknown Emby media folder. Reopen the Emby browser and try again.",
}


async def async_browse_error(hass: HomeAssistant | None, key: BrowseErrorKey) -> BrowseError:
    """Translate before sending: HA's browse commands forward only str(error)."""
    message = _BROWSE_ERRORS[key]
    if hass is not None:
        translations = await async_get_translations(
            hass, hass.config.language, "exceptions", {DOMAIN}
        )
        message = translations.get(f"component.{DOMAIN}.exceptions.{key}.message", message)
    return BrowseError(message)


class _BrowsePolicy(TypedDict):
    IsDisabled: bool


class _BrowseProfile(TypedDict):
    Id: str
    Policy: _BrowsePolicy


def _parse_browse_policy(record_id: str, policy: object) -> _BrowseProfile | None:
    """Build a typed profile only from an identified record with a boolean policy."""
    disabled: object = policy.get("IsDisabled") if isinstance(policy, dict) else None
    if not isinstance(disabled, bool):
        return None
    return {"Id": record_id, "Policy": {"IsDisabled": disabled}}


def is_browse_decade(value: str, *, suffix: str = "") -> bool:
    """Check the emitted numeric player or suffixed source decade identifier."""
    return re.fullmatch(r"[0-9]{3}0" + re.escape(suffix), value) is not None


async def async_require_browse_profile(
    coordinator: EmbyDataUpdateCoordinator, hass: HomeAssistant | None
) -> str:
    """Verify the entry's selected, enabled profile before browsing any node.

    BrowseError is handled by both HA browse WebSocket commands. Both frontends
    render its plain message, so do not expose profile IDs or upstream exceptions.
    """
    user_id = get_configured_user_id(coordinator.config_entry)
    if user_id is None:
        raise await async_browse_error(hass, "browse_profile_absent")

    try:
        # Keep list membership semantics; a direct user lookup may have different visibility.
        users: object = await coordinator.client.async_get_users(coalesce=True)
    except EmbyError as err:
        raise await async_browse_error(hass, "browse_profile_unverified") from err

    if not isinstance(users, list):
        raise await async_browse_error(hass, "browse_profile_unverified")

    malformed = False
    selected_disabled: bool | None = None
    for user in users:
        record_id: object = user.get("Id") if isinstance(user, dict) else None
        if not isinstance(record_id, str) or not record_id.strip():
            malformed = True
            continue

        profile = _parse_browse_policy(record_id, user.get("Policy"))
        if profile is None:
            if record_id == user_id:
                raise await async_browse_error(hass, "browse_profile_unverified")
            malformed = True
            continue

        if profile["Id"] != user_id:
            continue
        disabled = profile["Policy"]["IsDisabled"]
        if selected_disabled is not None and selected_disabled != disabled:
            raise await async_browse_error(hass, "browse_profile_unverified")
        selected_disabled = disabled

    if selected_disabled is False:
        return user_id
    if selected_disabled is None and malformed:
        raise await async_browse_error(hass, "browse_profile_unverified")
    raise await async_browse_error(hass, "browse_profile_unavailable")


# Issue #450: HA media content type -> Emby IncludeItemTypes. Conservative: a type
# with no clear Emby equivalent is absent, so it gives no filter (no narrowing)
# rather than guessing. Keys are MediaType values (HA 2026.2.3 const.py MediaType).
_CONTENT_TYPE_TO_EMBY: dict[str, frozenset[str]] = {
    "movie": frozenset({"Movie"}),
    "tvshow": frozenset({"Series", "Episode"}),
    "episode": frozenset({"Episode"}),
    "music": frozenset({"Audio", "MusicAlbum", "MusicArtist"}),
    "track": frozenset({"Audio"}),
    "album": frozenset({"MusicAlbum"}),
    "artist": frozenset({"MusicArtist"}),
    "video": frozenset({"Movie", "Series", "Episode", "MusicVideo", "Video"}),
}

# Issue #450: HA media filter class -> Emby IncludeItemTypes. Keys are MediaClass
# values (HA 2026.2.3 const.py MediaClass). A class absent here is unmappable.
_MEDIA_CLASS_TO_EMBY: dict[str, frozenset[str]] = {
    "movie": frozenset({"Movie"}),
    "tv_show": frozenset({"Series"}),
    "episode": frozenset({"Episode"}),
    "music": frozenset({"Audio", "MusicAlbum", "MusicArtist"}),
    "track": frozenset({"Audio"}),
    "album": frozenset({"MusicAlbum"}),
    "artist": frozenset({"MusicArtist"}),
    "video": frozenset({"Movie", "Series", "Episode", "MusicVideo", "Video"}),
}


def emby_types_for_search(query: SearchMediaQuery) -> frozenset[str] | None:
    """Return the Emby item types a media-source search may return (issue #450).

    The content-type filter and the class filter are each mapped on their own and
    then intersected, so a result must satisfy both the caller's content type and
    its classes. An unmappable content type or an unmappable class contributes no
    filter, so the caller never loses results to a value this integration cannot
    translate. No filter at all returns None, meaning every supported type.

    Args:
        query: The search query (media-source or media player).

    Returns:
        The allowed Emby item types, an empty set when the filters contradict each
        other, or None when there is no usable filter.
    """
    from_content: frozenset[str] | None = None
    if query.media_content_type:
        from_content = _CONTENT_TYPE_TO_EMBY.get(str(query.media_content_type))

    from_classes: frozenset[str] | None = None
    if query.media_filter_classes:
        mapped = [_MEDIA_CLASS_TO_EMBY.get(str(cls)) for cls in query.media_filter_classes]
        if all(types is not None for types in mapped):
            from_classes = frozenset().union(*[types for types in mapped if types is not None])

    if from_content is None:
        return from_classes
    if from_classes is None:
        return from_content
    return from_content & from_classes


# Mapping from Emby item types to Home Assistant MediaClass
_EMBY_TYPE_TO_MEDIA_CLASS: dict[str, MediaClass] = {
    "Movie": MediaClass.MOVIE,
    "Video": MediaClass.VIDEO,
    "Series": MediaClass.TV_SHOW,
    "Season": MediaClass.SEASON,
    "Episode": MediaClass.EPISODE,
    "Audio": MediaClass.TRACK,
    "MusicAlbum": MediaClass.ALBUM,
    "MusicArtist": MediaClass.ARTIST,
    "Playlist": MediaClass.PLAYLIST,
    "TvChannel": MediaClass.CHANNEL,
    "BoxSet": MediaClass.DIRECTORY,
    "CollectionFolder": MediaClass.DIRECTORY,
    "Folder": MediaClass.DIRECTORY,
}

# Emby types that are directly playable
_PLAYABLE_TYPES: frozenset[str] = frozenset(
    {
        "Movie",
        "Video",
        "Episode",
        "Audio",
        "TvChannel",
        "MusicVideo",
        "Trailer",
        "Playlist",
    }
)

# Emby types that can be expanded (have children). "Album" is a legacy alias
# for MusicAlbum that the media source has always treated as a container.
_EXPANDABLE_TYPES: frozenset[str] = frozenset(
    {
        "Series",
        "Season",
        "MusicAlbum",
        "Album",
        "MusicArtist",
        "Playlist",
        "BoxSet",
        "CollectionFolder",
        "Folder",
    }
)

# Lookups are case-insensitive so the media source (which passes lower-cased
# types) and the media player (which passes Emby's PascalCase) share one answer.
_PLAYABLE_KEYS: frozenset[str] = frozenset(t.lower() for t in _PLAYABLE_TYPES)
_EXPANDABLE_KEYS: frozenset[str] = frozenset(t.lower() for t in _EXPANDABLE_TYPES)


def encode_content_id(content_type: str, *ids: str) -> str:
    """Encode content type and IDs into a content_id string.

    Args:
        content_type: The type of content (library, series, season, etc.).
        ids: Variable number of IDs to include.

    Returns:
        Encoded content ID string in format "type:id1:id2:...".

    Examples:
        >>> encode_content_id("library", "abc123")
        'library:abc123'
        >>> encode_content_id("season", "series1", "season1")
        'season:series1:season1'
    """
    if ids:
        return f"{content_type}:{':'.join(ids)}"
    return content_type


def decode_content_id(content_id: str) -> tuple[str, list[str]]:
    """Decode content_id string into type and ID parts.

    Args:
        content_id: Encoded content ID string.

    Returns:
        Tuple of (content_type, list_of_ids).

    Examples:
        >>> decode_content_id("library:abc123")
        ('library', ['abc123'])
        >>> decode_content_id("season:series1:season1")
        ('season', ['series1', 'season1'])
        >>> decode_content_id("root")
        ('root', [])
    """
    parts = content_id.split(":")
    content_type = parts[0]
    ids = parts[1:] if len(parts) > 1 else []
    return content_type, ids


def emby_type_to_media_class(emby_type: str) -> MediaClass:
    """Map Emby item type to Home Assistant MediaClass.

    Args:
        emby_type: The Emby item type (Movie, Series, Episode, etc.).

    Returns:
        Corresponding HA MediaClass, defaults to DIRECTORY for unknown types.
    """
    return _EMBY_TYPE_TO_MEDIA_CLASS.get(emby_type, MediaClass.DIRECTORY)


def can_play_emby_type(emby_type: str) -> bool:
    """Check if an Emby item type is directly playable.

    Args:
        emby_type: The Emby item type.

    Returns:
        True if the item can be played directly.
    """
    return emby_type.lower() in _PLAYABLE_KEYS


def can_expand_emby_type(emby_type: str) -> bool:
    """Check if an Emby item type can be expanded (has children).

    Args:
        emby_type: The Emby item type.

    Returns:
        True if the item can be expanded to show children.
    """
    return emby_type.lower() in _EXPANDABLE_KEYS


__all__ = [
    "can_expand_emby_type",
    "can_play_emby_type",
    "decode_content_id",
    "emby_type_to_media_class",
    "encode_content_id",
]
