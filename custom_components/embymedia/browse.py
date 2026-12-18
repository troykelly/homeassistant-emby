"""Media browsing utilities for Emby integration."""

from __future__ import annotations

from homeassistant.components.media_player import MediaClass
from homeassistant.components.media_player.browse_media import SearchMediaQuery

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
