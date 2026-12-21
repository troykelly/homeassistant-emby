"""Drive explicit playback choices through HA's native Media Source."""

from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from homeassistant.components.media_source import MediaSourceItem, Unresolvable
from homeassistant.core import HomeAssistant

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import (
    CONF_MAX_AUDIO_BITRATE,
    CONF_MAX_VIDEO_BITRATE,
    CONF_USER_ID,
    DOMAIN,
)
from custom_components.embymedia.media_source import EmbyMediaSource
from custom_components.embymedia.playback_tracks import (
    TrackBrowser,
    TrackChoiceError,
    _route,
    _sources,
    _streams,
    async_track_labels,
)
from custom_components.embymedia.stream_proxy import async_sign_stream_path, validate_stream_params
from tests.test_browse_recovery_596 import _browse_ws
from tests.test_browse_recovery_596 import coordinator as _shared_coordinator
from tests.test_media_source_profile_340 import USER_A, USER_B

track_coordinator = _shared_coordinator


async def _children(hass: HomeAssistant, path: str) -> list[dict[str, object]]:
    ws = await _browse_ws(hass, path)
    ws.send_error.assert_not_called()
    return ws.send_result.call_args.args[1]["children"]


def _path(node: dict[str, object]) -> str:
    return str(node["media_content_id"]).removeprefix(f"media-source://{DOMAIN}")


@pytest.mark.parametrize("off", [False, True])
@pytest.mark.parametrize(
    ("target", "runtime", "hls"),
    [(None, 80_000_000, True), ("media_player.other", 80_000_000, False), (None, None, False)],
)
async def test_native_track_selection(
    hass: HomeAssistant,
    track_coordinator: MagicMock,
    off: bool,
    target: str | None,
    runtime: int | None,
    hls: bool,
) -> None:
    movie = {"Id": "movie-1", "Name": "Synthetic film", "Type": "Movie", "ProductionYear": 2026}
    track_coordinator.client.async_get_items.return_value = {"Items": [movie]}
    hass.config_entries.async_update_entry(
        track_coordinator.config_entry,
        options={CONF_MAX_VIDEO_BITRATE: 4000, CONF_MAX_AUDIO_BITRATE: 192},
    )
    server = track_coordinator.config_entry.runtime_data.server_coordinator
    server.data = {"server_version": "4.10.2.0"}
    server.last_update_success = True
    track_coordinator.client.async_get_playback_info = AsyncMock(
        return_value={
            "MediaSources": [
                {
                    "Id": "source-v1",
                    "SupportsTranscoding": True,
                    "RunTimeTicks": runtime,
                    "MediaStreams": [
                        {
                            "Type": "Audio",
                            "Index": 7,
                            "Language": "eng",
                            "DisplayTitle": "English AAC",
                        },
                        {
                            "Type": "Audio",
                            "Index": 2,
                            "Language": "deu",
                            "DisplayTitle": "German AAC",
                        },
                        {
                            "Type": "Subtitle",
                            "Index": 6,
                            "Language": "deu",
                            "Codec": "subrip",
                            "DeliveryMethod": "Encode",
                            "DisplayTitle": "German",
                        },
                    ],
                    "DefaultAudioStreamIndex": 2,
                    **({} if off else {"DefaultSubtitleStreamIndex": 6}),
                }
            ],
            "PlaySessionId": "b" * 32,
        }
    )
    track_coordinator.get_stream_url.side_effect = (
        lambda kind, item, params: async_sign_stream_path(
            hass, track_coordinator.server_id, kind, item, params
        )
    )
    root = await _children(hass, "/fixture-server")
    assert (
        root[0]["media_content_id"] == "media-source://embymedia/fixture-server/movielibrary/movies"
    )
    branch = next(n for n in root if n["title"] == "Audio & subtitles")
    libraries = await _children(hass, _path(branch))
    items = await _children(hass, _path(libraries[0]))
    assert items[0]["title"] == "Synthetic film (2026)"
    assert items[0]["can_expand"] and not items[0]["can_play"]
    track_coordinator.client.async_get_playback_info.assert_not_awaited()
    tracks = await _children(hass, _path(items[0]))
    german = next(n for n in tracks if "German" in str(n["title"]))
    choices = await _children(hass, _path(german))
    sid = -1 if off else 6
    leaf = next(
        n
        for n in choices
        if n["title"] == ("Play without subtitles" if off else "Play with German subtitles")
    )
    assert leaf["can_play"] and not leaf["can_expand"]
    media = EmbyMediaSource(hass)
    ident = _path(leaf).lstrip("/")
    direct = await media.async_resolve_media(MediaSourceItem(hass, DOMAIN, ident, target))
    assert direct.mime_type == ("application/x-mpegURL" if hls else "video/mp4")
    params = parse_qs(urlsplit(direct.url).query)
    assert params["AudioStreamIndex"] == ["2"]
    assert params["SubtitleStreamIndex"] == [str(sid)]
    assert params["SubtitleMethod"] == ["External" if off else "Encode"]
    assert params["authSig"]
    if hls:
        assert urlsplit(direct.url).path.endswith("/movie-1/main.m3u8")
        assert params["RunTimeTicks"] == ["80000000"]
        assert params["VideoBitrate"] == ["3808000"]
        assert params["AudioBitrate"] == ["192000"]
        assert params["UserId"] == [USER_A]
    else:
        assert params["Static"] == ["false"]
        assert params["MaxStreamingBitrate"] == ["4000000"]
        assert params["MaxAudioBitRate"] == ["192000"]
    assert (
        track_coordinator.client.async_get_playback_info.await_args.kwargs["media_source_id"]
        == "source-v1"
    )
    assert (
        track_coordinator.client.async_get_playback_info.await_args.kwargs["subtitle_stream_index"]
        == sid
    )
    assert (
        track_coordinator.client.async_get_playback_info.await_args.kwargs["audio_stream_index"]
        == 2
    )
    assert track_coordinator.client.async_get_items.await_args.kwargs["item_ids"] == "movie-1"
    track_coordinator.client.async_get_items.return_value = {"Items": []}
    with pytest.raises(Unresolvable, match="choose again"):
        await media.async_resolve_media(MediaSourceItem(hass, DOMAIN, ident, None))
    track_coordinator.get_session.assert_not_called()


async def test_ordinary_video_still_uses_default_track_negotiation(
    hass: HomeAssistant, track_coordinator: MagicMock
) -> None:
    track_coordinator.client.async_get_items.return_value = {
        "Items": [{"Id": "movie", "Name": "Film", "Type": "Movie"}]
    }
    track_coordinator.client.async_get_playback_info = AsyncMock(
        return_value={
            "MediaSources": [{"Id": "version-one", "Container": "mp4", "SupportsDirectPlay": True}],
            "PlaySessionId": "ordinary",
        }
    )
    track_coordinator.get_stream_url.side_effect = (
        lambda kind, item, params: async_sign_stream_path(
            hass, track_coordinator.server_id, kind, item, params
        )
    )
    [movie] = await _children(hass, "/fixture-server/movieazletter/movies/F")
    assert movie["can_play"] and not movie["can_expand"]
    ident = _path(movie).lstrip("/")
    assert ident == "fixture-server/movie/movie"
    resolved = await EmbyMediaSource(hass).async_resolve_media(
        MediaSourceItem(hass, DOMAIN, ident, None)
    )
    assert resolved.mime_type == "video/mp4"
    params = parse_qs(urlsplit(resolved.url).query)
    assert params["Static"] == ["true"]
    assert params["MediaSourceId"] == ["version-one"]
    assert not {"AudioStreamIndex", "SubtitleStreamIndex", "SubtitleMethod"} & params.keys()
    assert (
        not {"audio_stream_index", "subtitle_stream_index", "media_source_id"}
        & track_coordinator.client.async_get_playback_info.await_args.kwargs.keys()
    )


async def test_track_wire_requests() -> None:
    client = EmbyClient("emby.local", 8096, "test")
    with patch.object(client, "_request", new=AsyncMock(return_value={"Items": []})) as request:
        await client.async_get_items(
            "user", parent_id="library", item_ids="video", recursive=True, limit=1
        )
    assert request.await_args.args[0] == "GET"
    url = urlsplit(request.await_args.args[1])
    assert url.path == "/Users/user/Items"
    params = parse_qs(url.query)
    assert params["ParentId"] == ["library"]
    assert params["Ids"] == ["video"]
    assert params["Recursive"] == ["true"]
    assert params["Limit"] == ["1"]
    with patch.object(client, "_request_post_json", new=AsyncMock(return_value={})) as post:
        await client.async_get_playback_info(
            "video",
            "user",
            media_source_id="version-1",
            audio_stream_index=2,
            subtitle_stream_index=-1,
        )
    path, body = post.await_args.args
    assert path == "/Items/video/PlaybackInfo"
    assert body["MediaSourceId"] == "version-1"
    assert body["AudioStreamIndex"] == 2
    assert body["SubtitleStreamIndex"] == -1


@pytest.mark.parametrize("method", ["Encode", "External", "Embed", "None"])
def test_subtitle_method_allowlist(method: str) -> None:
    assert validate_stream_params({"SubtitleMethod": method}) == (method in {"Encode", "External"})


@pytest.mark.parametrize(
    "route",
    [
        "u",
        "other/library/lib",
        "u/library/..",
        "u/series/lib",
        "u/library/lib/nope",
        "u/library/lib/9999999950",
        "u/library/lib/51",
        "u/library/lib/50/50",
        "u/video/lib",
        "u/video/lib/..",
        "u/audio/lib/video/./2",
        "u/audio/lib/video/source/-1",
        "u/play/lib/video/source/1/-2",
        "u/unknown/lib",
    ],
)
def test_invalid_routes(route: str) -> None:
    with pytest.raises(TrackChoiceError):
        _route("u", route)


@pytest.mark.parametrize(
    "source", [{}, {"MediaStreams": [None]}, {"MediaStreams": [{"Index": 2}, {"Index": 2}]}]
)
def test_malformed_streams(source: dict[str, object]) -> None:
    with pytest.raises(TrackChoiceError):
        _streams(source, "Audio")


@pytest.mark.parametrize(
    "info", [None, {}, {"MediaSources": [None]}, {"MediaSources": [{"Id": "one"}, {"Id": "one"}]}]
)
def test_malformed_sources(info: object) -> None:
    with pytest.raises(TrackChoiceError):
        _sources(info)


@pytest.mark.parametrize("offset", [0, 50])
async def test_scoped_video_paging(
    hass: HomeAssistant, track_coordinator: MagicMock, offset: int
) -> None:
    hass.config.language = "de"
    track_coordinator.client.async_get_user_views.return_value = [
        {"Id": "movies", "Name": "Filme", "CollectionType": "movies"},
        {"Id": "music", "Name": "Musik", "CollectionType": "music"},
    ]
    prefix = "/fixture-server/playbacktracks"
    assert [n["title"] for n in await _children(hass, prefix)] == ["Filme"]
    track_coordinator.client.async_get_items.return_value = {
        "Items": [
            {"Id": f"video-{i}", "Name": f"Film {i}", "Type": "Movie"}
            for i in range(offset, min(64, offset + 50))
        ],
        "TotalRecordCount": 64,
    }
    nodes = await _children(hass, f"{prefix}/{USER_A}/library/movies/{offset}")
    assert len(nodes) == (51 if offset == 0 else 15)
    assert _path(nodes[-1]).endswith(f"/library/movies/{50 if not offset else 0}")
    track_coordinator.client.async_get_items.assert_awaited_once()
    assert track_coordinator.client.async_get_items.await_args.kwargs["limit"] == 50
    assert track_coordinator.client.async_get_items.await_args.kwargs["start_index"] == offset
    assert track_coordinator.client.async_get_items.await_args.kwargs["parent_id"] == "movies"
    track_coordinator.client.async_get_items.reset_mock()
    hass.config_entries.async_update_entry(
        track_coordinator.config_entry, data={CONF_USER_ID: USER_B}
    )
    ws = await _browse_ws(hass, _path(nodes[0]))
    assert "nicht mehr verfügbar" in ws.send_error.call_args.args[2]
    track_coordinator.client.async_get_items.assert_not_awaited()


async def test_hierarchical_tv_selection(hass: HomeAssistant, track_coordinator: MagicMock) -> None:
    track_coordinator.client.async_get_user_views.return_value = [
        {"Id": "tv", "Name": "TV", "CollectionType": "tvshows"}
    ]
    series = {"Id": "show", "Name": "Series", "Type": "Series"}
    season = {"Id": "season", "Name": "Season 1", "Type": "Season"}
    episode = {
        "Id": "ep",
        "Name": "First",
        "Type": "Episode",
        "SeriesName": "Series",
        "ParentIndexNumber": 1,
        "IndexNumber": 1,
    }
    track_coordinator.client.async_get_items.side_effect = [
        {"Items": [row]} for row in (series, series, season, season, episode)
    ]
    prefix = f"/fixture-server/playbacktracks/{USER_A}"
    [show] = await _children(hass, f"{prefix}/library/tv/0")
    [series_season] = await _children(hass, _path(show))
    [series_episode] = await _children(hass, _path(series_season))
    assert series_episode["title"] == "Series · S01E01 · First"
    assert not series_episode["can_play"]
    assert _path(series_episode).endswith("/video/tv/ep")
    assert [
        c.kwargs["parent_id"] for c in track_coordinator.client.async_get_items.await_args_list
    ] == ["tv", "tv", "show", "tv", "season"]


async def test_only_video_libraries_offer_track_branch(
    hass: HomeAssistant, track_coordinator: MagicMock
) -> None:
    track_coordinator.client.async_get_user_views.return_value = [
        {"Id": "music", "Name": "Music", "CollectionType": "music"}
    ]
    assert [n["title"] for n in await _children(hass, "/fixture-server")] == [
        "Music",
        "Continue Watching",
        "Favorites",
    ]


async def test_missing_server_and_profile_recovery(
    hass: HomeAssistant, track_coordinator: MagicMock
) -> None:
    media = EmbyMediaSource(hass)
    ws = await _browse_ws(hass, "/unknown/playbacktracks")
    assert "server is unavailable" in ws.send_error.call_args.args[2]
    for path in ("unknown/playbacktracks/choice", "fixture-server/playbacktracks"):
        with pytest.raises(Unresolvable, match="choose again"):
            await media.async_resolve_media(MediaSourceItem(hass, DOMAIN, path, None))
    track_coordinator.client.async_get_users.return_value = []
    with pytest.raises(Unresolvable, match="profile"):
        await media.async_resolve_media(
            MediaSourceItem(
                hass,
                DOMAIN,
                f"fixture-server/playbacktracks/{USER_A}/play/movies/movie/one/2/-1",
                None,
            )
        )


@pytest.mark.parametrize("language", ["de", "es", "fr", "it", "nl", "pt", "ru", "zh-Hans"])
async def test_subtitle_choice_starts_with_distinguishing_track(
    hass: HomeAssistant, language: str
) -> None:
    hass.config.language = language
    labels = await async_track_labels(hass)
    assert labels["play"].startswith("{track}")


async def test_version_and_track_disambiguation(
    hass: HomeAssistant, track_coordinator: MagicMock
) -> None:
    track_coordinator.client.async_get_items.return_value = {
        "Items": [{"Id": "movie", "Name": "Film", "Type": "Movie"}]
    }
    audio = [{"Type": "Audio", "Index": i, "DisplayTitle": "German"} for i in (2, 3)]
    subtitles = [
        {
            "Type": "Subtitle",
            "Index": i,
            "DisplayTitle": "German",
            "Codec": "subrip",
            "DeliveryMethod": "Encode",
        }
        for i in (4, 5)
    ]
    unsupported = [
        {"Type": "Subtitle", "Index": 6, "Codec": "pgs", "DeliveryMethod": "Encode"},
        {"Type": "Subtitle", "Index": 7, "Codec": "subrip", "DeliveryMethod": "External"},
        {
            "Type": "Subtitle",
            "Index": 8,
            "Codec": "subrip",
            "DeliveryMethod": "Encode",
            "IsExternal": True,
        },
        {"Type": "Audio", "Index": True},
    ]
    source = {
        "Id": "one",
        "Name": "Cinema",
        "SupportsTranscoding": True,
        "MediaStreams": audio + subtitles + unsupported,
    }
    track_coordinator.client.async_get_playback_info = AsyncMock(
        return_value={
            "MediaSources": [
                source,
                {**source, "Id": "two"},
                {**source, "Id": "."},
                {**source, "Id": "static", "SupportsTranscoding": False},
            ]
        }
    )
    prefix = f"/fixture-server/playbacktracks/{USER_A}"
    versions = await _children(hass, f"{prefix}/video/movies/movie")
    assert [n["title"] for n in versions] == ["Cinema · #1", "Cinema · #2"]
    rows = await _children(hass, _path(versions[1]))
    assert [n["title"] for n in rows] == ["German · #1", "German · #2"]
    leaves = await _children(hass, _path(rows[1]))
    assert [n["title"] for n in leaves] == [
        "Play without subtitles",
        "Play with German · #1 subtitles",
        "Play with German · #2 subtitles",
    ]
    assert all("/two/3/" in _path(n) for n in leaves)
    for tail in (
        "play/movies/movie/one/2/-1",
        "source/movies/movie/missing",
        "audio/movies/movie/one/9",
        "library/not-visible/0",
    ):
        ws = await _browse_ws(hass, f"{prefix}/{tail}")
        assert "choose again" in ws.send_error.call_args.args[2]
    media = EmbyMediaSource(hass)
    for tail in (
        "source/movies/movie/one",
        "play/movies/movie/one/2/-1",
        "play/not-visible/movie/one/2/-1",
    ):
        with pytest.raises(Unresolvable, match="choose again"):
            await media.async_resolve_media(
                MediaSourceItem(hass, DOMAIN, f"{prefix[1:]}/{tail}", None)
            )
    track_coordinator.client.async_get_playback_info.return_value = {"MediaSources": []}
    ws = await _browse_ws(hass, f"{prefix}/video/movies/movie")
    assert "No supported" in ws.send_error.call_args.args[2]
    with pytest.raises(TrackChoiceError):
        TrackBrowser(hass, track_coordinator, ".", await async_track_labels(hass))
    track_coordinator.get_stream_url.assert_not_called()
