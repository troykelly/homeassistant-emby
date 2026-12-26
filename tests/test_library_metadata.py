"""Sanitized library projection and audiobook offset contract (#704, #705)."""

from unittest.mock import MagicMock, patch

import pytest
from homeassistant.exceptions import ServiceValidationError

from custom_components.embymedia import library_metadata as m


@pytest.mark.parametrize(
    ("kind", "name", "expected"),
    [
        ("mixed", " Audio BOOKS ", "audiobooks"),
        ("music", "Audio books", "music"),
        ("audiobooks", "Fiction", "audiobooks"),
        ("books", "Books", "books"),
        ("", "Other", "mixed"),
        (None, "Audiobooks", "audiobooks"),
        ("http://internal", "Books", "mixed"),
    ],
)
def test_collection(kind: object, name: str, expected: str) -> None:
    assert m.collection_type({"CollectionType": kind, "Name": name}) == expected


BOOK = {
    "Type": "Audio",
    "Name": "Part one",
    "Id": "123",
    "IndexNumber": 1,
    "ParentIndexNumber": 2,
    "Album": "A book",
    "Artists": ["Author"],
    "People": [{"Name": "Reader", "Role": "Narrator", "Type": "Actor"}],
    "RunTimeTicks": 900000000,
    "UserData": {"PlaybackPositionTicks": 123456789, "Played": False},
    "Chapters": [{"StartPositionTicks": 0, "Name": "Start"}, {"StartPositionTicks": 250000000}],
    "ImageTags": {"Primary": "a1"},
    "BackdropImageTags": ["b2"],
}


def test_book() -> None:
    with patch.object(m, "async_sign_image_path", return_value="/signed") as sign:
        item = m.project(MagicMock(), "server", dict(BOOK), "audiobooks", "children")
    assert item == {
        "id": "123",
        "title": "Part one",
        "type": "audio",
        "playable": True,
        "container": False,
        "collection_type": "audiobooks",
        "index": 1,
        "parent_index": 2,
        "artist": "Author",
        "author": "Author",
        "narrator": "Reader",
        "album": "A book",
        "duration_seconds": 90,
        "position_seconds": 12.3456789,
        "played": False,
        "artwork": {"primary": "/signed", "backdrop": "/signed"},
    }
    assert [c.args[2:4] for c in sign.call_args_list] == [("123", "Primary"), ("123", "Backdrop")]
    assert m.chapters(BOOK) == [
        {"index": 0, "title": "Start", "start_seconds": 0},
        {"index": 1, "title": "Chapter 2", "start_seconds": 25},
    ]
    assert m.audiobook_position(BOOK, "audiobooks", "start", None) == 0
    assert m.audiobook_position(BOOK, "audiobooks", "resume", None) == 123456789
    assert m.audiobook_position(BOOK, "audiobooks", "chapter", 1) == 250000000


@pytest.mark.parametrize(
    ("changes", "mode", "index"),
    [
        ({"Type": "MusicAlbum"}, "start", None),
        ({"IsFolder": True}, "start", None),
        ({"UserData": {}}, "resume", None),
        ({"UserData": {"PlaybackPositionTicks": 900000000}}, "resume", None),
        ({"UserData": {"Played": True, "PlaybackPositionTicks": 20}}, "resume", None),
        ({}, "chapter", -1),
        ({}, "chapter", 2),
        ({}, "chapter", True),
        ({}, "chapter", None),
        ({}, "other", None),
        ({}, "start", 1),
    ],
)
def test_invalid_play(changes: dict[str, object], mode: str, index: int | None) -> None:
    with pytest.raises(ServiceValidationError):
        m.audiobook_position({**BOOK, **changes}, "audiobooks", mode, index)
    with pytest.raises(ServiceValidationError):
        m.audiobook_position(BOOK, "music", "start", None)


@pytest.mark.parametrize(
    "bad",
    [
        [None],
        [{}],
        [{"StartPositionTicks": True}],
        [{"StartPositionTicks": 0}] * 2,
        [{"StartPositionTicks": 900000000}],
        {"Name": "bad"},
        [{}] * 1001,
    ],
)
def test_invalid_chapters(bad: object) -> None:
    assert m.chapters({**BOOK, "Chapters": bad}) == []


def test_projection() -> None:
    raw = {
        "Id": "abc",
        "Name": "Title",
        "Type": "MusicAlbum",
        "SeriesName": "Series",
        "Overview": "https://internal/user?api_key=secret",
        "Path": "/hidden",
        "ProductionYear": 2025,
        "Artists": ["/mnt/private"],
        "ImageTags": {"Primary": "https://internal"},
        "AlbumId": "foreign",
        "AlbumPrimaryImageTag": "ab",
        "UserData": {"PlaybackPositionTicks": -5},
        "People": [None, {"Name": "Unknown", "Type": "Actor"}],
    }
    assert m.project(MagicMock(), "s", raw, "music", "children") == {
        "id": "abc",
        "title": "Title",
        "type": "music_album",
        "playable": False,
        "container": True,
        "collection_type": "music",
        "series": "Series",
        "year": 2025,
        "artwork": {},
    }
    with pytest.raises(ServiceValidationError):
        m.project(MagicMock(), "s", {**raw, "Id": "../unsafe"}, "music", "children")
    for name in ("Rock / Pop", "Is 2 < 3?", "<3", r"Mission: Impossible - 3\4"):
        assert (
            m.project(MagicMock(), "s", {**raw, "Name": name}, "music", "children")["title"] == name
        )
    for name in (
        "",
        "../unsafe",
        "/mnt/music",
        r"C:\music",
        "api_key = x",
        "<img src=x>",
        "https%3A%2F%2Finternal",
    ):
        assert (
            m.project(MagicMock(), "s", {**raw, "Name": name}, "music", "children")["title"]
            == "Untitled item"
        )
    assert (
        m.project(
            MagicMock(),
            "s",
            {"Id": "l", "Name": "Books", "CollectionType": "books"},
            "",
            "libraries",
        )["type"]
        == "library"
    )
    assert (
        m.project(MagicMock(), "s", {"Id": "g", "Name": "Rock"}, "music", "genres")["type"]
        == "genre"
    )
    assert (
        m.project(
            MagicMock(), "s", {"Id": "x", "Name": "Other", "Type": "unknown"}, "movies", "children"
        )["type"]
        == "unknown"
    )
