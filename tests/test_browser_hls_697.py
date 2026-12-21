"""Check when the native Media Source resolver selects seekable converted video."""

from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
from homeassistant.components.media_source import MediaSourceItem
from homeassistant.core import HomeAssistant

from custom_components.embymedia.const import (
    CONF_MAX_AUDIO_BITRATE,
    CONF_MAX_VIDEO_BITRATE,
    CONF_USER_ID,
    CONF_VIDEO_CONTAINER,
    DOMAIN,
    get_ha_device_id,
)
from custom_components.embymedia.media_source import EmbyMediaSource
from tests.test_browse_recovery_596 import coordinator as _shared_coordinator
from tests.test_media_source_profile_340 import USER_A
from tests.test_playback_tracks_684 import _children, _path

coordinator = _shared_coordinator
SESSION = "a" * 32
RUNTIME = 12 * 3600 * 10_000_000


def _setup(coordinator: MagicMock) -> dict[str, object]:
    coordinator.config_entry.runtime_data.server_coordinator.data = {
        "server_version": "4.10.2.0",
    }
    coordinator.config_entry.runtime_data.server_coordinator.last_update_success = True
    source: dict[str, object] = {
        "Id": "source-v1",
        "Container": "mkv",
        "SupportsTranscoding": True,
        "RunTimeTicks": RUNTIME,
    }
    coordinator.client.async_get_playback_info = AsyncMock(
        return_value={"MediaSources": [source], "PlaySessionId": SESSION}
    )
    coordinator.get_stream_url.return_value = "/previous-mp4"
    return source


@pytest.mark.parametrize("capped", [False, True])
@pytest.mark.parametrize("version", ["4.9.1.90", "4.10.2.0"])
async def test_decade_browser_video_resolves_to_signed_hls(
    hass: HomeAssistant, coordinator: MagicMock, capped: bool, version: str
) -> None:
    _setup(coordinator)
    coordinator.config_entry.runtime_data.server_coordinator.data["server_version"] = version
    if capped:
        hass.config_entries.async_update_entry(
            coordinator.config_entry,
            options={CONF_MAX_VIDEO_BITRATE: 2500, CONF_MAX_AUDIO_BITRATE: 96},
        )
    coordinator.client.async_get_items.return_value = {
        "Items": [{"Id": "movie", "Name": "Film", "ProductionYear": 2021, "Type": "Movie"}]
    }
    [movie] = await _children(hass, "/fixture-server/moviedecadeitems/movies/2020s")
    item = MediaSourceItem(hass, DOMAIN, _path(movie).lstrip("/"), None)
    resolver = EmbyMediaSource(hass)
    result = await resolver.async_resolve_media(item)
    assert result.mime_type == "application/x-mpegURL"
    url = urlsplit(result.url)
    assert url.path == "/api/embymedia/hls/fixture-server/movie/main.m3u8"
    query = parse_qs(url.query)
    assert query.pop("authSig")
    assert query == {
        "MediaSourceId": ["source-v1"],
        "UserId": [USER_A],
        "DeviceId": [get_ha_device_id(hass)],
        "PlaySessionId": [SESSION],
        "RunTimeTicks": [str(RUNTIME)],
        "VideoBitrate": ["2404000" if capped else "4000000"],
        "AudioBitrate": ["96000" if capped else "128000"],
    }
    coordinator.get_stream_url.assert_not_called()
    coordinator.client.async_get_server_info.assert_not_called()
    assert resolver.get_active_sessions(coordinator.config_entry.entry_id) == {
        SESSION: get_ha_device_id(hass)
    }


@pytest.mark.parametrize(
    "variant",
    [
        "direct",
        "target",
        "old",
        "unknown",
        "stale",
        "no_status",
        "no_runtime_data",
        "no_source",
        "dot_source",
        "no_session",
        "bad_session",
        "no_runtime",
        "too_long",
        "unscoped",
        "unsafe_user",
        "webm",
        "tiny_cap",
        "bad_item",
    ],
)
async def test_existing_stream_used_when_hls_ineligible(
    hass: HomeAssistant, coordinator: MagicMock, variant: str
) -> None:
    source = _setup(coordinator)
    info = coordinator.client.async_get_playback_info.return_value
    server = coordinator.config_entry.runtime_data.server_coordinator
    target = None
    item_id = "movie"
    if variant == "direct":
        source.update(SupportsDirectPlay=True, Container="mp4")
    elif variant == "target":
        target = "media_player.other"
    elif variant == "old":
        server.data["server_version"] = "4.9.1.89"
    elif variant == "unknown":
        server.data["server_version"] = "Unknown"
    elif variant == "stale":
        server.last_update_success = False
    elif variant == "no_status":
        server.data = None
    elif variant == "no_runtime_data":
        # Keep this fixture's session lookup while simulating missing server metadata.
        coordinator.config_entry.runtime_data.server_coordinator = None
    elif variant == "no_source":
        del source["Id"]
    elif variant == "dot_source":
        source["Id"] = "."
    elif variant == "no_session":
        del info["PlaySessionId"]
    elif variant == "bad_session":
        info["PlaySessionId"] = "not-hls"
    elif variant == "no_runtime":
        del source["RunTimeTicks"]
    elif variant == "too_long":
        source["RunTimeTicks"] = RUNTIME + 1
    elif variant == "unscoped":
        hass.config_entries.async_update_entry(coordinator.config_entry, data={CONF_USER_ID: ""})
    elif variant == "unsafe_user":
        hass.config_entries.async_update_entry(
            coordinator.config_entry, data={CONF_USER_ID: "invalid/user"}
        )
    elif variant == "webm":
        hass.config_entries.async_update_entry(
            coordinator.config_entry, options={CONF_VIDEO_CONTAINER: "webm"}
        )
    elif variant == "tiny_cap":
        hass.config_entries.async_update_entry(
            coordinator.config_entry, options={CONF_MAX_VIDEO_BITRATE: 1}
        )
    elif variant == "bad_item":
        item_id = "film.bad"
    item = MediaSourceItem(hass, DOMAIN, f"fixture-server/movie/{item_id}", target)
    result = await EmbyMediaSource(hass).async_resolve_media(item)
    assert result.url == "/previous-mp4"
    assert result.mime_type == ("video/webm" if variant == "webm" else "video/mp4")
    params = coordinator.get_stream_url.call_args.args[2]
    assert params["Static"] == ("true" if variant == "direct" else "false")
