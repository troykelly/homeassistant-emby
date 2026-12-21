"""Optional native Media Source tree for explicit video soundtrack selection."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.components.media_player import MediaClass
from homeassistant.components.media_source import BrowseMediaSource, PlayMedia
from homeassistant.helpers.translation import async_get_translations

from .browse import (
    MAX_BROWSE_OFFSET,
    async_page_links,
    require_current_browse_profile,
    validate_browse_items,
)
from .const import (
    CONF_MAX_AUDIO_BITRATE,
    CONF_MAX_VIDEO_BITRATE,
    DOMAIN,
    MIME_TYPE_HLS,
    get_ha_device_id,
)
from .exceptions import EmbyServerError
from .hls_proxy import async_get_hls_url
from .mp4_duration import MAX_RUNTIME_TICKS, MP4_DURATION_PARAM
from .stream_proxy import is_valid_media_source_id

if TYPE_CHECKING:
    from collections.abc import Callable

    from homeassistant.core import HomeAssistant

    from .const import (
        DeviceProfile,
        EmbyBrowseItem,
        EmbyLibraryItem,
        MediaSourceInfo,
        MediaStreamInfo,
        PlaybackInfoResponse,
    )
    from .coordinator import EmbyDataUpdateCoordinator


TRACKS_ROUTE = "playbacktracks"
_PAGE_SIZE = 50
_VIDEO_TYPES = ("Movie", "Episode", "Video", "MusicVideo")
_VIDEO_LIBRARIES = {"movies", "tvshows", "homevideos", "mixed", ""}
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_INDEX = re.compile(r"(?:0|[1-9][0-9]{0,8})")
_HLS_SERVER_VERSION = re.compile(r"[0-9]{1,5}(?:\.[0-9]{1,5}){3}")
_HLS_MIN_VERSION = (4, 9, 1, 90)
_HLS_MAX_RUNTIME_TICKS = 12 * 3600 * 10_000_000
_HLS_MAX_BITRATE = 999_999_999  # Maximum value accepted by the signed HLS route.
_PROFILE: DeviceProfile = {
    "Name": "Home Assistant browser track selection",
    "MaxStreamingBitrate": 40_000_000,
    "TranscodingProfiles": [
        {
            "Container": "mp4",
            "Type": "Video",
            "VideoCodec": "h264",
            "AudioCodec": "aac",
            "Protocol": "http",
            "Context": "Streaming",
        },
    ],
    "SubtitleProfiles": [{"Format": "srt", "Method": "Encode"}],
}
_LABELS = {
    "folder": "Audio & subtitles",
    "audio_unknown": "Audio {index}",
    "subtitle_unknown": "Track {index}",
    "version": "Version {index}",
    "off": "Play without subtitles",
    "play": "Play with {track} subtitles",
    "unavailable": "No supported audio or subtitle selection is available for this video.",
    "stale": "These playback choices are no longer available. Go back and choose again.",
}


def resolve_browser_hls(
    hass: HomeAssistant,
    coordinator: EmbyDataUpdateCoordinator,
    item_id: str,
    runtime: int | None,
    stream_params: dict[str, str],
) -> PlayMedia | None:
    """Use finite VOD only when negotiated details and server compatibility are known."""
    if (
        type(runtime) is not int
        or not 0 < runtime <= _HLS_MAX_RUNTIME_TICKS
        or not all(stream_params.get(key) for key in ("MediaSourceId", "PlaySessionId", "UserId"))
        or stream_params.get("MediaSourceId") == "."
    ):
        return None
    entry = coordinator.config_entry
    runtime_data = getattr(entry, "runtime_data", None)
    server = runtime_data.server_coordinator if runtime_data else None
    if server is None or server.last_update_success is not True or not server.data:
        return None
    version = server.data.get("server_version")
    if (
        not isinstance(version, str)
        or not _HLS_SERVER_VERSION.fullmatch(version)
        or tuple(map(int, version.split("."))) < _HLS_MIN_VERSION
    ):
        return None

    options = entry.options
    audio_limit = options.get(CONF_MAX_AUDIO_BITRATE)
    audio_rate = 128_000 if audio_limit is None else min(int(audio_limit) * 1000, _HLS_MAX_BITRATE)
    video_limit = options.get(CONF_MAX_VIDEO_BITRATE)
    # PlaybackInfo's MaxStreamingBitrate is a combined budget. Leave room for
    # the selected AAC audio when setting the separate HLS encoder rates.
    video_rate = (
        4_000_000
        if video_limit is None
        else min(int(video_limit) * 1000 - audio_rate, _HLS_MAX_BITRATE)
    )
    params: dict[str, str] = {
        key: stream_params[key]
        for key in (
            "MediaSourceId",
            "PlaySessionId",
            "UserId",
            "DeviceId",
            "AudioStreamIndex",
            "SubtitleStreamIndex",
            "SubtitleMethod",
        )
        if key in stream_params
    }
    params.update(
        VideoBitrate=str(video_rate), AudioBitrate=str(audio_rate), RunTimeTicks=str(runtime)
    )
    try:
        url = async_get_hls_url(hass, coordinator.server_id, item_id, params)
    except ValueError:
        # For example, Emby did not issue the expected VOD session ID shape.
        return None
    return PlayMedia(url=url, mime_type=MIME_TYPE_HLS)


def is_video_library(view: EmbyLibraryItem) -> bool:
    """Only expose explicit track choices in supported video collections."""
    return (
        _ID.fullmatch(view["Id"]) is not None and view.get("CollectionType", "") in _VIDEO_LIBRARIES
    )


class TrackChoiceError(EmbyServerError):
    """An explicit selection is unavailable or stale."""


class NoTrackChoices(TrackChoiceError):
    """No audio tracks on a compatible source."""


async def async_track_labels(hass: HomeAssistant) -> dict[str, str]:
    """Look up the native browser's translated labels and recovery messages."""
    values = await async_get_translations(hass, hass.config.language, "common", {DOMAIN})
    return {
        key: values.get(f"component.{DOMAIN}.common.playback_tracks_{key}", default)
        for key, default in _LABELS.items()
    }


def _index(value: str) -> int:
    if not _INDEX.fullmatch(value):
        raise TrackChoiceError("Invalid track index")
    return int(value)


@dataclass(frozen=True, slots=True)
class _Route:
    """Parsed values of one explicit browse or playback link."""

    kind: str
    library: str
    item: str | None = None
    offset: int = 0
    source: str | None = None
    audio: int | None = None
    subtitle: int | None = None


def _route(user: str, path: str) -> _Route:
    parts = path.split("/", 8)
    if len(parts) < 3 or parts[0] != user:
        raise TrackChoiceError("Stale playback profile")
    _, kind, library, *args = parts
    if not _ID.fullmatch(library):
        raise TrackChoiceError("Invalid playback library")
    if kind in {"library", "series", "season"}:
        parent = None
        if kind != "library":
            if not args or not _ID.fullmatch(args[0]):
                raise TrackChoiceError("Invalid playback parent")
            parent = args.pop(0)
        offset = _index(args[0]) if len(args) == 1 else 0
        if len(args) > 1 or offset > MAX_BROWSE_OFFSET or offset % _PAGE_SIZE:
            raise TrackChoiceError("Invalid playback page")
        return _Route(kind, library, parent, offset)
    counts = {"video": 1, "source": 2, "audio": 3, "play": 4}
    if counts.get(kind) != len(args) or not _ID.fullmatch(args[0]):
        raise TrackChoiceError("Invalid playback selection")
    item = args[0]
    source = args[1] if len(args) > 1 else None
    if source is not None and (not is_valid_media_source_id(source) or source == "."):
        raise TrackChoiceError("Invalid playback source")
    audio = _index(args[2]) if len(args) > 2 else None
    subtitle = (-1 if args[3] == "-1" else _index(args[3])) if kind == "play" else None
    return _Route(kind, library, item, source=source, audio=audio, subtitle=subtitle)


def _text(value: object) -> str:
    return " ".join(value.split())[:128] if isinstance(value, str) else ""


def _video_title(item: EmbyBrowseItem) -> str:
    name = item["Name"]
    if item["Type"] == "Episode":
        series = _text(item.get("SeriesName"))
        season, episode = item.get("ParentIndexNumber"), item.get("IndexNumber")
        number = (
            f"S{season:02d}E{episode:02d}" if type(season) is int and type(episode) is int else ""
        )
        return " · ".join(part for part in (series, number, name) if part)
    year = item.get("ProductionYear")
    return f"{name} ({year})" if type(year) is int and year > 0 else name


def _streams(source: MediaSourceInfo, kind: str) -> dict[int, MediaStreamInfo]:
    raw = source.get("MediaStreams")
    if not isinstance(raw, list):
        raise TrackChoiceError("Missing playback streams")
    result: dict[int, MediaStreamInfo] = {}
    seen: set[int] = set()
    for stream in raw:
        if not isinstance(stream, dict):
            raise TrackChoiceError("Invalid playback stream")
        index = stream.get("Index")
        if type(index) is not int or not 0 <= index <= 999_999_999:
            continue
        if index in seen:
            raise TrackChoiceError("Ambiguous playback indices")
        seen.add(index)
        if stream.get("Type") != kind:
            continue
        if kind == "Subtitle" and (
            stream.get("Codec") not in {"srt", "subrip"}
            or stream.get("IsExternal", False) is not False
            or stream.get("DeliveryMethod") != "Encode"
        ):
            continue
        result[index] = stream
    return result


def _sources(info: PlaybackInfoResponse) -> dict[str, MediaSourceInfo]:
    raw = info.get("MediaSources") if isinstance(info, dict) else None
    if not isinstance(raw, list):
        raise TrackChoiceError("Missing playback sources")
    result: dict[str, MediaSourceInfo] = {}
    seen: set[str] = set()
    for source in raw:
        if not isinstance(source, dict):
            raise TrackChoiceError("Invalid playback source")
        source_id = source.get("Id")
        if (
            not isinstance(source_id, str)
            or not is_valid_media_source_id(source_id)
            or source_id == "."
        ):
            continue
        if source_id in seen:
            raise TrackChoiceError("Ambiguous playback sources")
        seen.add(source_id)
        if source.get("SupportsTranscoding") is True and _streams(source, "Audio"):
            result[source_id] = source
    return result


def _unique[Key](labels: dict[Key, str]) -> dict[Key, str]:
    # Native rows have one label, so disambiguate visibly without leaking raw source IDs.
    counts = Counter(s.casefold() for s in labels.values())
    return {
        key: f"{label} · #{i}" if counts[label.casefold()] > 1 else label
        for i, (key, label) in enumerate(labels.items(), 1)
    }


class TrackBrowser:
    """Scope optional choices to one server and freshly verified browse profile."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: EmbyDataUpdateCoordinator,
        user: str,
        labels: dict[str, str],
    ) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.user = user
        self.labels = labels
        if not _ID.fullmatch(user):
            raise TrackChoiceError("Invalid playback profile")

    def node(
        self,
        title: str,
        *path: str,
        children: list[BrowseMediaSource] | None = None,
        play: bool = False,
    ) -> BrowseMediaSource:
        prefix = f"{self.coordinator.server_id}/{TRACKS_ROUTE}"
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"{prefix}/{self.user}/{'/'.join(path)}" if path else prefix,
            title=title,
            media_class=MediaClass.VIDEO if play else MediaClass.DIRECTORY,
            media_content_type="video/",
            can_play=play,
            can_expand=not play,
            children=children,
        )

    async def _libraries(self) -> dict[str, tuple[str, str]]:
        views = await self.coordinator.client.async_get_user_views(self.user)
        require_current_browse_profile(self.coordinator, self.user)
        return {
            v["Id"]: (v["Name"], v.get("CollectionType", "")) for v in views if is_video_library(v)
        }

    async def _member(self, parent: str, item_id: str, types: tuple[str, ...]) -> EmbyBrowseItem:
        result = await self.coordinator.client.async_get_items(
            self.user,
            parent_id=parent,
            item_ids=item_id,
            include_item_types=",".join(types),
            recursive=True,
            limit=1,
        )
        require_current_browse_profile(self.coordinator, self.user)
        validate_browse_items(result)
        items = result["Items"]
        if len(items) != 1 or items[0]["Id"] != item_id or items[0]["Type"] not in types:
            raise TrackChoiceError("Playback item no longer in library")
        return items[0]

    async def _list(self, route: _Route, title: str, types: tuple[str, ...]) -> BrowseMediaSource:
        route_parts = [route.kind, route.library]
        if route.item:
            route_parts.append(route.item)
        response = await self.coordinator.client.async_get_items(
            self.user,
            parent_id=route.item or route.library,
            include_item_types=",".join(types),
            recursive=True,
            sort_by="IndexNumber,SortName" if types in {("Episode",), ("Season",)} else "SortName",
            limit=_PAGE_SIZE,
            start_index=route.offset,
        )
        require_current_browse_profile(self.coordinator, self.user)
        validate_browse_items(response)
        rows = response["Items"][:_PAGE_SIZE]
        children = [
            self.node(
                _video_title(row),
                {"Series": "series", "Season": "season"}.get(row["Type"], "video"),
                route.library,
                row["Id"],
            )
            for row in rows
            if row["Type"] in types and _ID.fullmatch(row["Id"])
        ]
        total = response.get("TotalRecordCount")
        has_more = len(rows) == _PAGE_SIZE and (
            type(total) is not int or total <= 0 or route.offset + len(rows) < total
        )
        for offset, label in await async_page_links(
            self.hass, route.offset, has_more, page_size=_PAGE_SIZE
        ):
            children.append(self.node(label, *route_parts, str(offset)))
        require_current_browse_profile(self.coordinator, self.user)
        return self.node(title, *route_parts, str(route.offset), children=children)

    async def _info(
        self,
        item: str,
        source: str | None = None,
        audio: int | None = None,
        subtitle: int | None = None,
    ) -> PlaybackInfoResponse:
        max_video = self.coordinator.config_entry.options.get(CONF_MAX_VIDEO_BITRATE)
        info = await self.coordinator.client.async_get_playback_info(
            item,
            self.user,
            device_profile=_PROFILE,
            max_streaming_bitrate=int(max_video) * 1000 if max_video is not None else None,
            enable_direct_play=False,
            enable_direct_stream=False,
            enable_transcoding=True,
            media_source_id=source,
            audio_stream_index=audio,
            subtitle_stream_index=subtitle,
        )
        require_current_browse_profile(self.coordinator, self.user)
        return info

    def _audio_labels(self, source: MediaSourceInfo) -> dict[int, str]:
        return _unique(
            {
                i: _text(stream.get("DisplayTitle"))
                or " · ".join(
                    filter(
                        None, (_text(stream.get("Language")), _text(stream.get("Codec")).upper())
                    )
                )
                or self.labels["audio_unknown"].format(index=i)
                for i, stream in _streams(source, "Audio").items()
            }
        )

    async def browse(self, path: str | None) -> BrowseMediaSource:
        libraries = await self._libraries()
        if path is None:
            return self.node(
                self.labels["folder"],
                children=[self.node(name, "library", k, "0") for k, (name, _) in libraries.items()],
            )
        r = _route(self.user, path)
        if r.library not in libraries or r.kind == "play":
            raise TrackChoiceError("Not a playback browse node")
        library_name, library_kind = libraries[r.library]
        if r.kind == "library":
            return await self._list(
                r, library_name, ("Series",) if library_kind == "tvshows" else _VIDEO_TYPES
            )
        assert r.item is not None
        if r.kind in {"series", "season"}:
            series = r.kind == "series"
            row = await self._member(r.library, r.item, ("Series",) if series else ("Season",))
            return await self._list(r, row["Name"], ("Season",) if series else ("Episode",))
        video = await self._member(r.library, r.item, _VIDEO_TYPES)
        sources = _sources(await self._info(r.item, r.source))
        title = _video_title(video)
        if r.source is None:
            if not sources:
                raise NoTrackChoices("No supported streams")
            if len(sources) > 1:
                labels = _unique(
                    {
                        key: _text(src.get("Name")) or self.labels["version"].format(index=i)
                        for i, (key, src) in enumerate(sources.items(), 1)
                    }
                )
                return self.node(
                    title,
                    "video",
                    r.library,
                    r.item,
                    children=[
                        self.node(label, "source", r.library, r.item, key)
                        for key, label in labels.items()
                    ],
                )
            source_id = next(iter(sources))
        else:
            source_id = r.source
        if source_id not in sources:
            raise TrackChoiceError("Playback source disappeared")
        source = sources[source_id]
        audio = self._audio_labels(source)
        tail = [r.library, r.item, source_id]
        if r.audio is None:
            return self.node(
                title,
                r.kind,
                *(tail if r.kind == "source" else tail[:2]),
                children=[
                    self.node(label, "audio", *tail, str(index)) for index, label in audio.items()
                ],
            )
        if r.audio not in audio:
            raise TrackChoiceError("Audio stream disappeared")
        tail.append(str(r.audio))
        sub = _unique(
            {
                i: _text(s.get("DisplayTitle"))
                or _text(s.get("Language"))
                or self.labels["subtitle_unknown"].format(index=i)
                for i, s in _streams(source, "Subtitle").items()
            }
        )
        choices = [self.node(self.labels["off"], "play", *tail, "-1", play=True)]
        choices.extend(
            self.node(self.labels["play"].format(track=label), "play", *tail, str(i), play=True)
            for i, label in sub.items()
        )
        return self.node(audio[r.audio], "audio", *tail, children=choices)

    async def resolve(
        self, path: str, register: Callable[[str, str, str], None], *, web_browser: bool = False
    ) -> PlayMedia:
        r = _route(self.user, path)
        if r.kind != "play" or r.library not in await self._libraries():
            raise TrackChoiceError("Not a playable selection")
        assert (
            r.item is not None
            and r.source is not None
            and r.audio is not None
            and r.subtitle is not None
        )
        await self._member(r.library, r.item, _VIDEO_TYPES)
        info = await self._info(r.item, r.source, r.audio, r.subtitle)
        source = _sources(info).get(r.source)
        play_id = info.get("PlaySessionId")
        if (
            source is None
            or r.audio not in _streams(source, "Audio")
            or source.get("DefaultAudioStreamIndex") != r.audio
            or not isinstance(play_id, str)
            or not is_valid_media_source_id(play_id)
            or (
                r.subtitle >= 0
                and (
                    r.subtitle not in _streams(source, "Subtitle")
                    or source.get("DefaultSubtitleStreamIndex") != r.subtitle
                )
            )
            or (r.subtitle == -1 and source.get("DefaultSubtitleStreamIndex") not in (None, -1))
        ):
            raise TrackChoiceError("Playback selection no longer matches negotiation")
        device = get_ha_device_id(self.hass)
        params = {
            "Container": "mp4",
            "VideoCodec": "h264",
            "AudioCodec": "aac",
            "Static": "false",
            "UserId": self.user,
            "DeviceId": device,
            "PlaySessionId": play_id,
            "MediaSourceId": r.source,
            "AudioStreamIndex": str(r.audio),
            "SubtitleStreamIndex": str(r.subtitle),
            "SubtitleMethod": "Encode" if r.subtitle >= 0 else "External",
        }
        runtime = source.get("RunTimeTicks")
        if web_browser and (
            hls := resolve_browser_hls(self.hass, self.coordinator, r.item, runtime, params)
        ):
            register(self.coordinator.config_entry.entry_id, play_id, device)
            return hls
        if type(runtime) is int and 0 < runtime <= MAX_RUNTIME_TICKS:
            params[MP4_DURATION_PARAM] = str(runtime)
        options = self.coordinator.config_entry.options
        for key, param in (
            (CONF_MAX_VIDEO_BITRATE, "MaxStreamingBitrate"),
            (CONF_MAX_AUDIO_BITRATE, "MaxAudioBitRate"),
        ):
            if (limit := options.get(key)) is not None:
                params[param] = str(int(limit) * 1000)
        url = self.coordinator.get_stream_url("video", r.item, params)
        register(self.coordinator.config_entry.entry_id, play_id, device)
        return PlayMedia(url=url, mime_type="video/mp4")
