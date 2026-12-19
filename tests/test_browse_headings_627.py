"""Regression tests for native folder metadata and browse headings (#627)."""

from __future__ import annotations

import json
from pathlib import Path
from string import Formatter
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.media_player import MediaClass, MediaType
from homeassistant.components.media_player.errors import BrowseError
from homeassistant.components.media_source import BrowseMediaSource, MediaSourceItem
from homeassistant.core import HomeAssistant

from custom_components.embymedia import browse
from custom_components.embymedia.browse import async_browse_labels, async_browse_title
from custom_components.embymedia.const import CONF_USER_ID, DOMAIN
from custom_components.embymedia.media_player import EmbyMediaPlayer
from custom_components.embymedia.media_source import _ITEM_ROUTE_LABELS, EmbyMediaSource
from tests.test_browse_recovery_596 import coordinator as coordinator


@pytest.fixture(name="browse_coordinator")
def _browse_coordinator(request: pytest.FixtureRequest) -> MagicMock:
    """Reuse the no-player fixture from the native browse tests."""
    return request.getfixturevalue(coordinator.__name__)


def test_generic_item_route_label_keys() -> None:
    """Case-insensitive dispatch can route types also handled by exact routes."""
    assert _ITEM_ROUTE_LABELS.keys() == (
        browse._PLAYABLE_KEYS | browse._EXPANDABLE_KEYS | {"artist", "person", "track"}
    ) - {"playlist", "collection", "boxset"}
    assert set(_ITEM_ROUTE_LABELS.values()) <= browse._BROWSE_LABELS.keys()


@pytest.mark.parametrize(
    ("canonical", "route_type", "method", "title", "media_class", "content_type"),
    [
        ("boxset", "BoxSet", "collection", "Sammlung", MediaClass.DIRECTORY, "video/"),
        ("collection", "CoLLection", "collection", "Sammlung", MediaClass.DIRECTORY, "video/"),
        ("playlist", "PlayList", "playlist", "Wiedergabeliste", MediaClass.PLAYLIST, "audio/"),
    ],
)
async def test_container_routes_use_profile_and_bounded_paging(
    hass: HomeAssistant,
    browse_coordinator: MagicMock,
    canonical: str,
    route_type: str,
    method: str,
    title: str,
    media_class: MediaClass,
    content_type: str,
) -> None:
    """Mixed case uses the same user-scoped pages as canonical container URLs."""
    hass.config.language = "de"
    source = EmbyMediaSource(hass)
    user_id = browse_coordinator.config_entry.data[CONF_USER_ID]
    items = [{"Id": str(i), "Name": f"Track {i}", "Type": "Audio"} for i in range(102)]
    endpoint = AsyncMock(side_effect=[items[:101], items[:101], items[100:], items[100:]])
    setattr(browse_coordinator.client, f"async_get_{method}_items", endpoint)
    canonical_id = f"fixture-server/{canonical}/child"

    async def open_route(identifier: str) -> BrowseMediaSource:
        return await source.async_browse_media(MediaSourceItem(hass, DOMAIN, identifier, None))

    primary = await open_route(canonical_id)
    alias = await open_route(f"fixture-server/{route_type}/child")
    assert browse_coordinator.client.async_get_items.await_count == 0
    assert [entry.args for entry in endpoint.await_args_list] == [(user_id, "child")] * 2
    assert [entry.kwargs for entry in endpoint.await_args_list] == [
        {"start_index": 0, "limit": 101},
        {"start_index": 0, "limit": 101},
    ]
    next_id = f"{canonical_id}/page/100"
    for result in (primary, alias):
        assert result.identifier == canonical_id
        assert (result.title, result.media_class, result.media_content_type) == (
            title,
            media_class,
            content_type,
        )
        assert result.children is not None
        assert len(result.children) == 101
        assert result.children[99].title == "Track 99"
        assert result.children[100].identifier == next_id

    for identifier in (next_id, f"fixture-server/{route_type}/child/page/100"):
        page = await open_route(identifier)
        endpoint.assert_awaited_with(user_id, "child", start_index=100, limit=101)
        assert page.identifier == identifier
        assert page.children is not None
        assert [item.title for item in page.children[:2]] == ["Track 100", "Track 101"]
        assert len(page.children) == 3  # The third entry returns to the previous page.
        assert page.children[2].identifier == f"{canonical_id}/page/0"
    browse_coordinator.client.async_get_items.assert_not_awaited()


async def test_unmapped_item_route_has_safe_handling(
    hass: HomeAssistant, browse_coordinator: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new expandable type gets a safe label; unsupported types remain rejected."""
    hass.config.language = "de"
    source = EmbyMediaSource(hass)
    item = MediaSourceItem(hass, DOMAIN, "fixture-server/futuretype/child", None)
    with pytest.raises(BrowseError):
        await source.async_browse_media(item)
    browse_coordinator.client.async_get_items.assert_not_awaited()
    monkeypatch.setattr(browse, "_EXPANDABLE_KEYS", browse._EXPANDABLE_KEYS | {"futuretype"})
    result = await source.async_browse_media(item)
    assert result.title == "Ordner"
    assert result.identifier == item.identifier


@pytest.mark.parametrize("broken", ["{Partition}", "{}", "{", "{partition.missing}"])
async def test_invalid_translation_template_uses_english(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    """Do not make a browse page unavailable for malformed runtime copy."""

    async def translations(_hass: HomeAssistant | None) -> dict[str, str]:
        return {f"component.{DOMAIN}.common.browse_movies_partition": broken}

    monkeypatch.setattr(browse, "_async_browse_translations", translations)
    assert await async_browse_title(hass, "movies_partition", partition="#") == "Movies - #"


async def test_folder_and_video_keep_names_capabilities_and_artwork(
    hass: HomeAssistant, browse_coordinator: MagicMock
) -> None:
    """Use stock directory and video classes for two equal-title library tiles."""
    hass.config.language = "de"
    browse_coordinator.client.async_get_items.return_value = {
        "Items": [
            {"Id": "dir", "Name": "Folder", "Type": "Folder", "ImageTags": {"Primary": "art"}},
            {"Id": "vid", "Name": "Folder", "Type": "Video"},
        ]
    }
    browse_coordinator.get_image_url.return_value = (
        "/api/embymedia/image/fixture-server/dir/Primary"
    )
    source = EmbyMediaSource(hass)
    global_result = await source.async_browse_media(
        MediaSourceItem(hass, DOMAIN, "fixture-server/library/home", None)
    )
    player = EmbyMediaPlayer(browse_coordinator, "fixture-device")
    player.hass = hass
    entity_result = await player.async_browse_media(media_content_id="library:home")

    for result in (global_result, entity_result):
        assert result.children is not None
        folder, video = result.children
        assert folder.title == video.title == "Folder"
        assert folder.media_class == MediaClass.DIRECTORY
        assert video.media_class == MediaClass.VIDEO
        assert (folder.can_expand, folder.can_play) == (True, False)
        assert (video.can_expand, video.can_play) == (False, True)
        assert folder.thumbnail == "/api/embymedia/image/fixture-server/dir/Primary"
        assert video.thumbnail is None
    assert global_result.children is not None
    assert [child.identifier for child in global_result.children] == [
        "fixture-server/folder/dir",
        "fixture-server/video/vid",
    ]
    assert [child.media_content_type for child in global_result.children] == ["video/"] * 2
    assert entity_result.children is not None
    assert [child.media_content_id for child in entity_result.children] == [
        "library:dir",
        "item:vid",
    ]
    assert [child.media_content_type for child in entity_result.children] == [MediaType.VIDEO] * 2


@pytest.mark.parametrize(
    ("language", "folder"),
    [
        ("de", "Ordner"),
        ("en", "Folder"),
        ("en-AU", "Folder"),
        ("es", "Carpeta"),
        ("fr", "Dossier"),
        ("it", "Cartella"),
        ("nl", "Map"),
        ("pt", "Pasta"),
        ("ru", "Папка"),
        ("zh-Hans", "文件夹"),
        ("xx", "Folder"),
    ],
)
async def test_runtime_catalog_language(hass: HomeAssistant, language: str, folder: str) -> None:
    """Resolve all shipped locale catalogs through the shared HA helper."""
    hass.config.language = language
    assert await async_browse_title(hass, "folder") == folder
    labels = await async_browse_labels(hass)
    if language == "xx":
        language = "en"
    catalog = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN / "translations"
    common = json.loads((catalog / f"{language}.json").read_text(encoding="utf-8"))["common"]
    assert labels == {
        key.removeprefix("browse_"): value
        for key, value in common.items()
        if key.startswith("browse_")
        and key
        not in {
            "browse_previous_page",
            "browse_next_page",
            "browse_resume",
            "browse_favorites",
            "browse_allmovies",
            "browse_allseries",
        }
    }


@pytest.mark.parametrize(
    ("route", "global_title", "player_title"),
    [
        ("library/home", "Mediathek", "Mediathek"),
        ("folder/dir", "Ordner", None),
        ("movielibrary/movies", "Filme", "Filmbibliothek"),
        ("tvlibrary/series", "Serien", "Serienbibliothek"),
        ("movieazletter/movies/#", "#", "Filme - #"),
        ("tvazletter/series/#", "#", "Serien - #"),
        ("movieyearitems/movies/2024", "2024", "Filme - 2024"),
        ("moviedecadeitems/movies/2020s", "2020s", None),
        ("musiclibrary/music", "Musikbibliothek", "Musikbibliothek"),
        ("musicartistletter/music/A", "Künstler - A", "Künstler - A"),
        ("musicalbumletter/music/#", "Alben - #", "Alben - #"),
        ("moviegenreitems/movies/id", "Genre", "Filme nach Genre"),
        ("moviestudioitems/movies/id", "Studio", "Filme nach Studio"),
        ("tvgenreitems/series/id", "Genre", "Serien nach Genre"),
        ("tvstudioitems/series/id", "Studio", "Serien nach Studio"),
    ],
)
async def test_localized_route_headings(
    hass: HomeAssistant,
    browse_coordinator: MagicMock,
    route: str,
    global_title: str,
    player_title: str | None,
) -> None:
    """Read real locale catalogs through HA while keeping route IDs and arguments."""
    hass.config.language = "de"
    source = EmbyMediaSource(hass)
    page = await source.async_browse_media(
        MediaSourceItem(hass, DOMAIN, f"fixture-server/{route}", None)
    )
    assert page.title == global_title
    assert page.identifier == f"fixture-server/{route}"
    if player_title is not None:
        player = EmbyMediaPlayer(browse_coordinator, "fixture-device")
        player.hass = hass
        identifier = route.replace("/", ":")
        result = await player.async_browse_media(media_content_id=identifier)
        assert result.title == player_title
        assert result.media_content_id == identifier


@pytest.mark.parametrize("language", ["de", "xx"])
async def test_localizes_movie_menu_but_not_user_library_names(
    hass: HomeAssistant, browse_coordinator: MagicMock, language: str
) -> None:
    """Only integration-owned tiles change; an identical user title does not."""
    hass.config.language = language
    source = EmbyMediaSource(hass)
    root = await source.async_browse_media(MediaSourceItem(hass, DOMAIN, "fixture-server", None))
    assert root.children is not None
    assert root.children[0].title == "Movies"
    assert root.children[0].identifier == "fixture-server/movielibrary/movies"
    menu = await source.async_browse_media(
        MediaSourceItem(hass, DOMAIN, root.children[0].identifier, None)
    )
    assert menu.children is not None
    assert [child.title for child in menu.children] == (
        ["A-Z", "Jahr", "Jahrzehnt", "Genre", "Studio", "Sammlungen", "Alle Filme"]
        if language == "de"
        else ["A-Z", "Year", "Decade", "Genre", "Studio", "Collections", "All Movies"]
    )
    player = EmbyMediaPlayer(browse_coordinator, "fixture-device")
    player.hass = hass
    result = await player.async_browse_media(media_content_id="movielibrary:movies")
    assert result.children is not None
    assert [child.title for child in result.children] == (
        [
            "A-Z",
            "Jahr",
            "Jahrzehnt",
            "Genre",
            "Studio",
            "Personen",
            "Schlagwörter",
            "Sammlungen",
            "Alle Filme",
        ]
        if language == "de"
        else [
            "A-Z",
            "Year",
            "Decade",
            "Genre",
            "Studio",
            "People",
            "Tags",
            "Collections",
            "All Movies",
        ]
    )


def test_all_browse_heading_catalogs_have_matching_template_fields() -> None:
    """Require every shipped locale to cover the same browse keys and placeholders."""
    component = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN

    def browse_labels(path: Path) -> dict[str, str]:
        return {
            key: value
            for key, value in json.loads(path.read_text(encoding="utf-8"))["common"].items()
            if key.startswith("browse_")
        }

    base = browse_labels(component / "strings.json")
    assert base["browse_folder"] == "Folder"
    assert base["browse_movies_partition"] == "Movies - {partition}"
    assert browse_labels(component / "translations" / "en.json") == base
    formatter = Formatter()
    for catalog in (component / "translations").glob("*.json"):
        labels = browse_labels(catalog)
        assert labels.keys() == base.keys(), catalog
        for key, value in labels.items():
            assert value.strip(), (catalog, key)
            assert {field for _, field, _, _ in formatter.parse(value)} == {
                field for _, field, _, _ in formatter.parse(base[key])
            }, (catalog, key)
