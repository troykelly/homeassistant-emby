"""Signed, same-origin proxy for Emby's finite MPEG-TS HLS playlists."""

from __future__ import annotations

import asyncio
import logging
import re
from decimal import Decimal
from http import HTTPStatus
from typing import TYPE_CHECKING, Final
from urllib.parse import urlencode

import aiohttp
from aiohttp import hdrs, web
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import STORAGE_KEY, async_sign_path
from homeassistant.components.http.const import KEY_HASS_REFRESH_TOKEN_ID
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.http import KEY_HASS

from .const import DOMAIN, HEADER_AUTHORIZATION, MIME_TYPE_HLS
from .mp4_duration import parse_runtime_ticks
from .proxy_stream import abort_committed_response
from .stream_proxy import (
    STREAM_CHUNK_SIZE,
    STREAM_CONNECT_TIMEOUT,
    STREAM_READ_IDLE_TIMEOUT,
    STREAM_SIGN_EXPIRY,
    is_valid_media_source_id,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .coordinator import EmbyDataUpdateCoordinator

MAX_PLAYLIST_BYTES: Final = 4 * 1024 * 1024
MAX_SEGMENTS: Final = 21600  # 12 hours at two-second segments
PLAYLIST_TIMEOUT: Final = 60  # Total fetch and rewrite deadline, not just socket idle.
_LOGGER = logging.getLogger(__name__)
_SESSION_RE = re.compile(r"[0-9a-f]{32}")
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_SEGMENT_RE = re.compile(r"(0|[1-9][0-9]{0,4})\.ts")
_DURATION_RE = re.compile(r"#EXTINF:([0-9]{1,3}(?:\.[0-9]{1,7})?),[^\r\n]*")
_TARGET_RE = re.compile(r"#EXT-X-TARGETDURATION:([1-9][0-9]?)")
_INDEX_RE = re.compile(r"0|[1-9][0-9]{0,5}")
_RATE_RE = re.compile(r"[1-9][0-9]{0,8}")
_HEADER = ("#EXTM3U", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-VERSION:3")
_PATH: Final = "/api/embymedia/hls/{server_id}/{item_id}/{resource}"
_FIELDS: Final = frozenset(
    {
        "MediaSourceId",
        "UserId",
        "DeviceId",
        "PlaySessionId",
        "VideoBitrate",
        "AudioBitrate",
        "AudioStreamIndex",
        "SubtitleStreamIndex",
        "SubtitleMethod",
        "RunTimeTicks",
    }
)
_FIXED_PARAMS: Final = {
    "VideoCodec": "h264",
    "AudioCodec": "aac",
    "SegmentContainer": "ts",
    "SegmentLength": "2",
    "MinSegments": "1",
    "AllowVideoStreamCopy": "false",
    "AllowAudioStreamCopy": "false",
}


def _valid_params(params: dict[str, str]) -> bool:
    """Validate each allowed input before constructing a fixed Emby endpoint."""
    if not _SESSION_RE.fullmatch(params.get("PlaySessionId", "")):
        return False
    for key, value in params.items():
        if key in ("MediaSourceId", "UserId", "DeviceId") and not is_valid_media_source_id(value):
            return False
        if key in ("VideoBitrate", "AudioBitrate") and not _RATE_RE.fullmatch(value):
            return False
        if key == "AudioStreamIndex" and not _INDEX_RE.fullmatch(value):
            return False
        if key == "SubtitleStreamIndex" and value != "-1" and not _INDEX_RE.fullmatch(value):
            return False
        if key == "SubtitleMethod" and value not in ("Encode", "External"):
            return False
        if key == "RunTimeTicks" and parse_runtime_ticks(value) is None:
            return False
    return True


def _signed_url(
    hass: HomeAssistant, server_id: str, item_id: str, resource: str, params: dict[str, str]
) -> str:
    path = _PATH.format(server_id=server_id, item_id=item_id, resource=resource)
    return async_sign_path(
        hass, f"{path}?{urlencode(params)}", STREAM_SIGN_EXPIRY, use_content_user=True
    )


def async_get_hls_url(
    hass: HomeAssistant, server_id: str, item_id: str, params: dict[str, str]
) -> str:
    """Return the finite HLS media playlist's signed relative URL (main loop only)."""
    filtered = {key: value for key, value in params.items() if key in _FIELDS}
    if (
        not _ID_RE.fullmatch(server_id)
        or not _ID_RE.fullmatch(item_id)
        or not _valid_params(filtered)
    ):
        raise ValueError("Invalid HLS stream parameters")
    return _signed_url(hass, server_id, item_id, "main.m3u8", filtered)


def _parse_playlist(body: bytes, session_id: str, runtime: str | None) -> tuple[str, list[Decimal]]:
    """Accept only the observed finite Emby TS media playlist dialect."""
    lines = body.decode("ascii").splitlines()
    if len(lines) < 8 or len(lines) > 2 * MAX_SEGMENTS + 6:
        raise ValueError("Invalid playlist length")
    if (
        tuple(lines[:3]) != _HEADER
        or lines[4] != "#EXT-X-MEDIA-SEQUENCE:0"
        or lines[-1] != "#EXT-X-ENDLIST"
    ):
        raise ValueError("Not an Emby VOD playlist")
    target = _TARGET_RE.fullmatch(lines[3])
    if target is None or (len(lines) - 6) % 2:
        raise ValueError("Invalid VOD header")
    durations: list[Decimal] = []
    for index, offset in enumerate(range(5, len(lines) - 1, 2)):
        duration = _DURATION_RE.fullmatch(lines[offset])
        if (
            duration is None
            or lines[offset + 1] != f"hls1/main/{index}.ts?PlaySessionId={session_id}"
        ):
            raise ValueError("Invalid VOD segment")
        seconds = Decimal(duration[1])
        # HLS compares EXTINF rounded to the nearest integer to target duration.
        if not 0 < seconds < Decimal(target[1]) + Decimal("0.5"):
            raise ValueError("Invalid segment duration")
        durations.append(seconds)
    if (ticks := parse_runtime_ticks(runtime)) is not None:
        remaining = Decimal(ticks) / 10_000_000 - sum(durations[:-1])
        if 0 < remaining < durations[-1]:
            durations[-1] = remaining
    return target[1], durations


async def _rewrite_playlist(
    response: aiohttp.ClientResponse,
    hass: HomeAssistant,
    server_id: str,
    item_id: str,
    params: dict[str, str],
) -> str:
    body = bytearray()
    async for chunk in response.content.iter_chunked(STREAM_CHUNK_SIZE):
        if len(body) + len(chunk) > MAX_PLAYLIST_BYTES:
            raise ValueError("Playlist too large")
        body.extend(chunk)
    session_id = params["PlaySessionId"]
    target, durations = _parse_playlist(bytes(body), session_id, params.get("RunTimeTicks"))
    lines = [*_HEADER, f"#EXT-X-TARGETDURATION:{target}", "#EXT-X-MEDIA-SEQUENCE:0"]
    for index, duration in enumerate(durations):
        lines.extend(
            (
                f"#EXTINF:{duration.normalize():f},",
                _signed_url(hass, server_id, item_id, f"{index}.ts", {"PlaySessionId": session_id}),
            )
        )
        if index % 64 == 63:
            await asyncio.sleep(0)
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


def _find_coordinator(hass: HomeAssistant, server_id: str) -> EmbyDataUpdateCoordinator | None:
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if hasattr(entry, "runtime_data") and entry.runtime_data is not None:
            coordinator: EmbyDataUpdateCoordinator = entry.runtime_data.session_coordinator
            if coordinator.server_id == server_id:
                return coordinator
    return None


def async_setup_hls_proxy(hass: HomeAssistant) -> None:
    """Register the authenticated HLS proxy once per HA process."""
    hass.http.register_view(EmbyHlsProxyView())


class EmbyHlsProxyView(HomeAssistantView):
    """Proxy only signed item/session-specific VOD playlists and TS segments."""

    url = _PATH
    name = "api:embymedia:hls"
    requires_auth = True

    async def get(
        self, request: web.Request, server_id: str, item_id: str, resource: str
    ) -> web.StreamResponse:
        """Validate the content-user identity and serve one fixed upstream route."""
        hass = request.app[KEY_HASS]
        token = hass.data.get(STORAGE_KEY)
        if (
            hdrs.AUTHORIZATION in request.headers
            or not token
            or request.get(KEY_HASS_REFRESH_TOKEN_ID) != token
        ):
            return web.Response(status=HTTPStatus.UNAUTHORIZED)
        if not _ID_RE.fullmatch(server_id) or not _ID_RE.fullmatch(item_id):
            return web.Response(status=HTTPStatus.BAD_REQUEST)
        main = resource == "main.m3u8"
        if not main and (
            not (segment := _SEGMENT_RE.fullmatch(resource)) or int(segment[1]) >= MAX_SEGMENTS
        ):
            return web.Response(status=HTTPStatus.BAD_REQUEST)
        params = {
            key: request.query[key]
            for key in (_FIELDS if main else ("PlaySessionId",))
            if key in request.query
        }
        if not _valid_params(params):
            return web.Response(status=HTTPStatus.BAD_REQUEST)
        coordinator = _find_coordinator(hass, server_id)
        if coordinator is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        if main:
            upstream_params = {
                "VideoBitrate": "4000000",
                "AudioBitrate": "128000",
                **params,
                **_FIXED_PARAMS,
            }
            upstream_params.pop("RunTimeTicks", None)
            if params.get("SubtitleStreamIndex", "-1") != "-1":
                upstream_params.setdefault("SubtitleMethod", "Encode")
            endpoint = "main.m3u8"
        else:
            upstream_params = {"PlaySessionId": params["PlaySessionId"]}
            endpoint = f"hls1/main/{resource}"
        url = f"{coordinator.client.base_url}/Videos/{item_id}/{endpoint}?{urlencode(upstream_params)}"
        session = async_get_clientsession(hass)
        timeout = aiohttp.ClientTimeout(
            total=None,
            connect=STREAM_CONNECT_TIMEOUT,
            sock_connect=STREAM_CONNECT_TIMEOUT,
            sock_read=STREAM_READ_IDLE_TIMEOUT,
        )
        stream: web.StreamResponse | None = None
        try:
            async with (
                asyncio.timeout(PLAYLIST_TIMEOUT if main else None),
                session.get(
                    url,
                    headers={HEADER_AUTHORIZATION: coordinator.client.api_key},
                    timeout=timeout,
                    allow_redirects=False,
                ) as response,
            ):
                if 300 <= response.status < 400:
                    _LOGGER.debug("Emby HLS upstream redirected: HTTP %d", response.status)
                    return web.Response(status=HTTPStatus.BAD_GATEWAY)
                if response.status != HTTPStatus.OK:
                    _LOGGER.debug("Emby HLS upstream failure: HTTP %d", response.status)
                    return web.Response(status=response.status)
                content_type = (
                    response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                )
                if content_type in (
                    "text/html",
                    "application/xhtml+xml",
                    "application/json",
                    "text/json",
                ) or content_type.endswith("+json"):
                    _LOGGER.debug("Emby HLS upstream returned a nonmedia response")
                    return web.Response(status=HTTPStatus.BAD_GATEWAY)
                if main:
                    text = await _rewrite_playlist(response, hass, server_id, item_id, params)
                    return web.Response(
                        text=text,
                        content_type=MIME_TYPE_HLS,
                        headers={"Cache-Control": "private, no-store"},
                    )
                stream = web.StreamResponse(
                    headers={"Content-Type": "video/mp2t", "Cache-Control": "private, no-store"}
                )
                if (
                    "Content-Length" in response.headers
                    and response.headers.get("Content-Encoding", "identity") == "identity"
                ):
                    stream.headers["Content-Length"] = response.headers["Content-Length"]
                await stream.prepare(request)
                async for chunk in response.content.iter_chunked(STREAM_CHUNK_SIZE):
                    await stream.write(chunk)
            await stream.write_eof()
            return stream
        except asyncio.CancelledError:
            abort_committed_response(request, stream)
            raise
        except (aiohttp.ClientError, OSError, ValueError) as err:
            _LOGGER.debug(
                "Emby HLS %s request failed: %s",
                "playlist" if main else "segment",
                type(err).__name__,
            )
            if stream is not None and abort_committed_response(request, stream):
                return stream
            return web.Response(
                status=HTTPStatus.GATEWAY_TIMEOUT
                if isinstance(err, TimeoutError)
                else HTTPStatus.BAD_GATEWAY
            )
