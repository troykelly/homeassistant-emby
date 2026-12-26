"""Project approved Emby rows into a bounded, credential-free HA response."""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING, Final
from urllib.parse import unquote

from homeassistant.exceptions import ServiceValidationError

from .image_proxy import async_sign_image_path

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_UNSAFE = re.compile(
    r"://|(?:^|\s)(?:\.{0,2}[\\/]|[a-z]:[\\/])(?=\S)|\\\\|</?[a-z!]|"
    r"(?:api[_-]?key|x-emby-token|authsig|access_token)\s*[:=]|[\x00-\x08\x0b-\x1f]",
    re.I,
)
_TICKS: Final = 10_000_000
_TYPES: Final = {
    "Movie": "movie",
    "Video": "video",
    "MusicVideo": "music_video",
    "Audio": "audio",
    "AudioBook": "audio_book",
    "Book": "book",
    "Series": "series",
    "Episode": "episode",
    "Season": "season",
    "MusicArtist": "music_artist",
    "MusicAlbum": "music_album",
    "Folder": "folder",
    "BoxSet": "box_set",
    "Playlist": "playlist",
    "Genre": "genre",
    "MusicGenre": "genre",
    "Photo": "photo",
    "PhotoAlbum": "photo_album",
}
_CONTAINERS: Final = {
    "library",
    "series",
    "season",
    "folder",
    "music_album",
    "music_artist",
    "box_set",
    "genre",
    "photo_album",
    "playlist",
}


def collection_type(row: dict[str, object]) -> str:
    """Do not infer books from ordinary music, filenames or the presence of chapters."""
    kind = str(row.get("CollectionType") or "mixed").lower()
    name = "".join(str(row.get("Name")).casefold().split())
    if kind in ("audiobooks", "audiobook") or (
        kind in ("mixed", "folders") and name == "audiobooks"
    ):
        return "audiobooks"
    return kind if _ID.fullmatch(kind) else "mixed"


def _text(value: object, limit: int = 256) -> str | None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or _UNSAFE.search(unicodedata.normalize("NFKC", unquote(value)))
    ):
        return None
    return value.strip()[:limit]


def _ticks(value: object) -> int:
    return value if type(value) is int and 0 <= value < 2**63 else 0


def _progress(row: dict[str, object]) -> tuple[int, int, bool]:
    data = row.get("UserData")
    duration = _ticks(row.get("RunTimeTicks"))
    position = _ticks(data.get("PlaybackPositionTicks")) if isinstance(data, dict) else 0
    played = isinstance(data, dict) and data.get("Played") is True
    return duration, position if position < duration else 0, played


def _chapter_rows(row: dict[str, object]) -> list[tuple[str, int]]:
    raw = row.get("Chapters")
    if not isinstance(raw, list) or len(raw) > 1000:
        return []
    duration = _ticks(row.get("RunTimeTicks"))
    result: list[tuple[str, int]] = []
    previous = -1
    for chapter in raw:
        start = chapter.get("StartPositionTicks") if isinstance(chapter, dict) else None
        if type(start) is not int or not previous < start < duration:
            return []
        result.append((_text(chapter.get("Name"), 128) or f"Chapter {len(result) + 1}", start))
        previous = start
    return result


def chapters(row: dict[str, object]) -> list[dict[str, object]]:
    """Keep chapter indices stable; reject the entire table if one offset is invalid."""
    return [
        {"index": i, "title": name, "start_seconds": start / _TICKS}
        for i, (name, start) in enumerate(_chapter_rows(row))
    ]


def _is_book(row: dict[str, object], kind: str) -> bool:
    return row.get("IsFolder", False) is False and (
        row.get("Type") == "AudioBook" or (row.get("Type") == "Audio" and kind == "audiobooks")
    )


def audiobook_position(
    item: dict[str, object], collection_type: str, mode: str, chapter_index: int | None
) -> int:
    """Resolve only a current profile's server-supplied ticks, never caller offsets."""
    if _is_book(item, collection_type):
        if mode == "chapter" and type(chapter_index) is int:
            table = _chapter_rows(item)
            if 0 <= chapter_index < len(table):
                return table[chapter_index][1]
        if chapter_index is None:
            if mode == "start":
                return 0
            _, position, played = _progress(item)
            if mode == "resume" and position and not played:
                return position
    raise ServiceValidationError("The requested audiobook operation is unavailable")


def capabilities(item: dict[str, object], kind: str) -> dict[str, bool]:
    """Describe item eligibility, not client support for a remote command."""
    book = _is_book(item, kind)
    _, position, played = _progress(item)
    return {
        "start": book,
        "resume": book and bool(position) and not played,
        "chapter": book and bool(_chapter_rows(item)),
        "seek": False,
        "speed": False,
        "bookmark": False,
    }


def _art(
    hass: HomeAssistant, server_id: str, item_id: str, row: dict[str, object]
) -> dict[str, str]:
    tags = row.get("ImageTags")
    primary = tags.get("Primary") if isinstance(tags, dict) else None
    backgrounds = row.get("BackdropImageTags")
    backdrop = backgrounds[0] if isinstance(backgrounds, list) and backgrounds else None
    result = {}
    for label, tag, width in [("Primary", primary, "600"), ("Backdrop", backdrop, "1280")]:
        if isinstance(tag, str) and _ID.fullmatch(tag):
            result[label.lower()] = async_sign_image_path(
                hass, server_id, item_id, label, {"maxWidth": width, "tag": tag}
            )
    return result


def _credits(row: dict[str, object], kind: str) -> dict[str, str]:
    fields = {}
    artists = row.get("Artists")
    artist = _text(artists[0]) if isinstance(artists, list) and artists else None
    if artist:
        fields["artist"] = artist
    if kind == "audiobooks" or row.get("Type") == "AudioBook":
        people = row.get("People")
        if isinstance(people, list):
            for person in people[:64]:
                if isinstance(person, dict) and (name := _text(person.get("Name"))):
                    for role in ("Author", "Narrator"):
                        if role in (person.get("Role"), person.get("Type")):
                            fields.setdefault(role.lower(), name)
        if author := _text(row.get("Author")) or _text(row.get("AlbumArtist")) or artist:
            fields.setdefault("author", author)
        if narrator := _text(row.get("Narrator")):
            fields.setdefault("narrator", narrator)
    return fields


def project(
    hass: HomeAssistant, server_id: str, row: dict[str, object], kind: str, view: str
) -> dict[str, object]:
    """Allowlist metadata and sign only artwork belonging to this authorized row."""
    item_id = row.get("Id")
    title = _text(row.get("Name")) or "Untitled item"
    if not isinstance(item_id, str) or not _ID.fullmatch(item_id):
        raise ServiceValidationError("Invalid Emby library item")
    media_type = _TYPES.get(str(row.get("Type")), "unknown")
    if view == "libraries":
        media_type = "library"
        kind = collection_type(row)
    elif view == "genres":
        media_type = "genre"
    container = media_type in _CONTAINERS or row.get("IsFolder") is True
    playable = not container and media_type in (
        "movie",
        "episode",
        "audio",
        "audio_book",
        "music_video",
        "video",
    )
    result: dict[str, object] = {
        "id": item_id,
        "title": title,
        "type": media_type,
        "collection_type": kind,
        "playable": playable,
        "container": container,
        "artwork": _art(hass, server_id, item_id, row),
    }
    for key, source in [
        ("year", "ProductionYear"),
        ("index", "IndexNumber"),
        ("parent_index", "ParentIndexNumber"),
    ]:
        value = row.get(source)
        if type(value) is int and 0 <= value <= 999999:
            result[key] = value
    for key, source in [("overview", "Overview"), ("album", "Album"), ("series", "SeriesName")]:
        if text := _text(row.get(source), 2048 if key == "overview" else 256):
            result[key] = text
    result.update(_credits(row, kind))
    duration, position, played = _progress(row)
    if duration:
        result.update(
            duration_seconds=duration / _TICKS, position_seconds=position / _TICKS, played=played
        )
    return result
