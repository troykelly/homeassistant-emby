"""Emby stream proxy view.

Clients never receive the Emby server API key in a stream URL. Stream URLs
handed to clients are HA-signed paths to this view (see
``async_sign_stream_path``). The view requires a valid HA signature, fetches
the stream from Emby server-side, sends the key only in the ``X-Emby-Token``
header and forwards the client's ``Range`` header so seeking works.

Stream signatures are item-bound (the path carries the server, kind and item
id), expire after ``STREAM_SIGN_EXPIRY`` and are never single-use: players
issue repeated Range requests against the same URL.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import timedelta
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

from .const import DOMAIN, HEADER_AUTHORIZATION
from .mp4_duration import MP4_DURATION_PARAM, iter_with_mp4_duration, parse_runtime_ticks
from .proxy_stream import abort_committed_response

if TYPE_CHECKING:
    from collections.abc import Mapping

    from homeassistant.core import HomeAssistant

    from .coordinator import EmbyDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

# Chunk size for streaming media bodies (64KB)
STREAM_CHUNK_SIZE = 65536

# Stream timeouts (seconds). Bound pool acquisition, socket connection and
# read idle time. Do not set aiohttp's ``total``: it would cut off a long,
# progressing stream mid-playback.
STREAM_CONNECT_TIMEOUT = 10
STREAM_READ_IDLE_TIMEOUT = 30

# Lifetime of a signed stream URL handed to clients.
STREAM_SIGN_EXPIRY: Final = timedelta(hours=24)

# Stream kinds map to an Emby upstream path. Only these kinds are routable.
_KIND_TO_UPSTREAM: Final[dict[str, str]] = {
    "video": "/Videos/{item_id}/stream",
    "audio": "/Audio/{item_id}/universal",
}

# Item ids are restricted to a strict allowlist so a crafted path cannot alter
# the upstream Emby request (no '?', '/', '&', '#', '..', whitespace).
_ITEM_ID_RE: Final = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_KIND_RE: Final = re.compile(r"^(?:video|audio)$")

# Stream parameter values: letters, digits and a few separators. Commas allow
# container lists; dots and dashes allow codec and version tokens. Forbidden
# characters ('?', '/', '&', '#', whitespace, '..') never match because the
# regex does not allow '/' or '&' and the traversal check rejects '..'.
_PARAM_VALUE_RE: Final = re.compile(r"^[A-Za-z0-9_,.-]{1,256}$")

VIDEO_CONTAINER_MIME: Final[Mapping[str, str]] = {
    "mp4": "video/mp4",
    "mkv": "video/x-matroska",
    "webm": "video/webm",
}

# Query parameters the client may supply. Anything else is dropped before the
# upstream URL is built, so client input cannot reach Emby unvalidated.
_FORWARDED_PARAMS: Final = frozenset(
    {
        "Container",
        "Static",
        "VideoCodec",
        "AudioCodec",
        "MaxWidth",
        "MaxHeight",
        "AudioStreamIndex",
        "SubtitleStreamIndex",
        "SubtitleMethod",
        "MaxAudioBitRate",
        "MaxStreamingBitrate",
        "TranscodingContainer",
        "TranscodingProtocol",
        "MaxSampleRate",
        "MediaSourceId",
        "PlaySessionId",
        "UserId",
        "DeviceId",
    }
)

_PROXY_URL_TEMPLATE: Final = "/api/embymedia/stream/{server_id}/{kind}/{item_id}"


def _safe_stream_value(value: str) -> bool:
    """Check the shared character and length limits for query values."""
    return _PARAM_VALUE_RE.fullmatch(value) is not None and ".." not in value


def is_valid_media_source_id(value: object) -> bool:
    """Accept only nonempty, bounded stream tokens from PlaybackInfo."""
    return isinstance(value, str) and _safe_stream_value(value)


def validate_stream_params(params: dict[str, str]) -> bool:
    """Return True when every forwarded parameter value is safe to pass upstream.

    Keys outside the forwarded allowlist are ignored (they are never sent).

    Args:
        params: Client-supplied or signing query parameters.

    Returns:
        False if any forwarded value contains an unsafe character or is empty.
    """
    for key, value in params.items():
        if key not in _FORWARDED_PARAMS:
            continue
        if key == "SubtitleMethod" and value not in {"Encode", "External"}:
            return False
        if not _safe_stream_value(value):
            return False
    return True


def _filter_params(params: dict[str, str]) -> dict[str, str]:
    """Return only the forwarded parameters from a mapping."""
    return {key: value for key, value in params.items() if key in _FORWARDED_PARAMS}


def async_sign_stream_path(
    hass: HomeAssistant,
    server_id: str,
    kind: str,
    item_id: str,
    params: dict[str, str],
) -> str:
    """Return an HA-signed relative path to the stream proxy for one item.

    The signature binds the path (server ID, stream kind and item ID) and all
    included query parameters, and expires after ``STREAM_SIGN_EXPIRY``. No
    server key is included.

    Args:
        hass: Home Assistant instance.
        server_id: The Emby server ID.
        kind: The stream kind ("video" or "audio").
        item_id: The item ID.
        params: Allowlisted upstream parameters and optional proxy-only MP4 duration.

    Returns:
        A relative path with an ``authSig`` query parameter.
    """
    query = _filter_params(params)
    if (duration := params.get(MP4_DURATION_PARAM)) is not None:
        query[MP4_DURATION_PARAM] = duration
    path = _PROXY_URL_TEMPLATE.format(server_id=server_id, kind=kind, item_id=item_id)
    if query:
        path = f"{path}?{urlencode(query)}"
    return async_sign_path(hass, path, STREAM_SIGN_EXPIRY, use_content_user=True)


async def async_setup_stream_proxy(hass: HomeAssistant) -> None:
    """Set up the Emby stream proxy view.

    Args:
        hass: Home Assistant instance.
    """
    hass.http.register_view(EmbyStreamProxyView())
    _LOGGER.debug("Emby stream proxy view registered")


class EmbyStreamProxyView(HomeAssistantView):
    """Proxy view for Emby media streams.

    Home Assistant authenticates requests; only its content-user signed URLs
    are accepted here. The Emby server key is sent to Emby in the
    ``X-Emby-Token`` header and is never placed in a URL.

    URL pattern: /api/embymedia/stream/{server_id}/{kind}/{item_id}
    """

    url = _PROXY_URL_TEMPLATE
    name = "api:embymedia:stream"
    requires_auth = True

    async def get(
        self,
        request: web.Request,
        server_id: str,
        kind: str,
        item_id: str,
    ) -> web.StreamResponse:
        """Handle GET (and Range) requests for a stream.

        Args:
            request: The aiohttp request.
            server_id: The Emby server ID.
            kind: The stream kind ("video" or "audio").
            item_id: The item ID.

        Returns:
            A streaming response with the media data, or an error response.
        """
        hass = request.app[KEY_HASS]
        # HA authenticates bearer headers before signed paths. Only accept
        # the content-user identity from the signature validation middleware,
        # and refuse authorization headers rather than assume the URL was checked.
        content_token = hass.data.get(STORAGE_KEY)
        if (
            hdrs.AUTHORIZATION in request.headers
            or not content_token
            or request.get(KEY_HASS_REFRESH_TOKEN_ID) != content_token
        ):
            return web.Response(status=HTTPStatus.UNAUTHORIZED)

        if not _KIND_RE.fullmatch(kind) or not _ITEM_ID_RE.fullmatch(item_id):
            return web.Response(status=HTTPStatus.BAD_REQUEST, text="Invalid stream request")

        params = dict(request.query)
        runtime_ticks = parse_runtime_ticks(params.pop(MP4_DURATION_PARAM, None))
        if not validate_stream_params(params):
            return web.Response(status=HTTPStatus.BAD_REQUEST, text="Invalid stream request")

        coordinator = self._find_coordinator(hass, server_id)
        if coordinator is None:
            return web.Response(
                status=HTTPStatus.NOT_FOUND,
                text=f"Server {server_id} not found",
            )

        emby_url = self._build_emby_url(coordinator.client.base_url, kind, item_id, params)
        headers: dict[str, str] = {HEADER_AUTHORIZATION: coordinator.client.api_key}
        range_header = request.headers.get("Range")
        if range_header is not None:
            headers["Range"] = range_header

        session = async_get_clientsession(hass)
        timeout = aiohttp.ClientTimeout(
            total=None,
            connect=STREAM_CONNECT_TIMEOUT,
            sock_connect=STREAM_CONNECT_TIMEOUT,
            sock_read=STREAM_READ_IDLE_TIMEOUT,
        )
        stream_response: web.StreamResponse | None = None
        try:
            async with session.get(
                emby_url,
                headers=headers,
                timeout=timeout,
                allow_redirects=False,
            ) as response:
                # Never relay a redirect to the client.
                if HTTPStatus.MULTIPLE_CHOICES <= response.status < HTTPStatus.BAD_REQUEST:
                    _LOGGER.warning(
                        "Emby stream request returned redirect %s; not relayed",
                        response.status,
                    )
                    return web.Response(
                        status=HTTPStatus.BAD_GATEWAY,
                        text="Unexpected redirect from Emby server",
                    )

                if response.status not in (HTTPStatus.OK, HTTPStatus.PARTIAL_CONTENT):
                    return web.Response(status=response.status, text="Stream unavailable")

                stream_response = web.StreamResponse(
                    status=response.status,
                    headers=self._build_response_headers(
                        response.headers,
                        VIDEO_CONTAINER_MIME.get(params.get("Container", ""))
                        if kind == "video"
                        else None,
                    ),
                )
                await stream_response.prepare(request)
                chunks = response.content.iter_chunked(STREAM_CHUNK_SIZE)
                if (
                    runtime_ticks is not None
                    and kind == "video"
                    and params.get("Container") == "mp4"
                    and params.get("Static") == "false"
                    and response.status == HTTPStatus.OK
                    and "Content-Range" not in response.headers
                    and response.headers.get("Content-Encoding", "identity").lower() == "identity"
                    and stream_response.content_type == "video/mp4"
                    and range_header in (None, "bytes=0-")
                ):
                    async for chunk in iter_with_mp4_duration(chunks, runtime_ticks):
                        await stream_response.write(chunk)
                else:
                    async for chunk in chunks:
                        await stream_response.write(chunk)
            await stream_response.write_eof()
            return stream_response

        except asyncio.CancelledError:
            abort_committed_response(request, stream_response)
            raise
        except (aiohttp.ClientError, OSError) as err:
            if stream_response is not None and abort_committed_response(request, stream_response):
                _LOGGER.warning("Emby stream interrupted: %s", type(err).__name__)
                return stream_response
            if isinstance(err, TimeoutError):
                _LOGGER.warning("Timeout fetching stream from Emby")
                return web.Response(
                    status=HTTPStatus.GATEWAY_TIMEOUT,
                    text="Timeout fetching stream from Emby server",
                )
            _LOGGER.warning("Error fetching stream from Emby: %s", type(err).__name__)
            return web.Response(
                status=HTTPStatus.BAD_GATEWAY,
                text=(
                    "Network error fetching stream from Emby server"
                    if isinstance(err, aiohttp.ClientError)
                    else "Error fetching stream from Emby server"
                ),
            )

    def _find_coordinator(
        self,
        hass: HomeAssistant,
        server_id: str,
    ) -> EmbyDataUpdateCoordinator | None:
        """Find the coordinator for a server ID.

        Args:
            hass: Home Assistant instance.
            server_id: The server ID to find.

        Returns:
            The coordinator if found, None otherwise.
        """
        for entry in hass.config_entries.async_loaded_entries(DOMAIN):
            if hasattr(entry, "runtime_data") and entry.runtime_data is not None:
                coordinator: EmbyDataUpdateCoordinator = entry.runtime_data.session_coordinator
                if hasattr(coordinator, "server_id") and coordinator.server_id == server_id:
                    return coordinator
                if entry.unique_id == server_id:
                    return coordinator
        return None

    def _build_emby_url(
        self,
        base_url: str,
        kind: str,
        item_id: str,
        query_params: dict[str, str],
    ) -> str:
        """Build the upstream Emby stream URL. Contains no credentials.

        Args:
            base_url: The Emby server base URL.
            kind: The stream kind (already validated).
            item_id: The item ID (already validated).
            query_params: Client query parameters (filtered to the allowlist).

        Returns:
            The full URL to fetch the stream from Emby.
        """
        url = f"{base_url}{_KIND_TO_UPSTREAM[kind].format(item_id=item_id)}"
        forwarded = _filter_params(query_params)
        if not forwarded:
            return url
        return f"{url}?{urlencode(forwarded)}"

    def _build_response_headers(
        self, upstream: Mapping[str, str], video_mime: str | None
    ) -> dict[str, str]:
        """Copy the media headers a player needs for progressive playback and seeking.

        Args:
            upstream: The upstream response headers (case-insensitive mapping).
            video_mime: MIME type of the signed video container, when known.

        Returns:
            Response headers for the client.
        """
        content_type = upstream.get("Content-Type", "application/octet-stream")
        if (
            video_mime
            and content_type.partition(";")[0].strip().lower() == "application/octet-stream"
        ):
            content_type = video_mime
        result: dict[str, str] = {
            "Content-Type": content_type,
            "Accept-Ranges": upstream.get("Accept-Ranges", "bytes"),
        }
        for name in ("Content-Length", "Content-Range"):
            if name in upstream:
                result[name] = upstream[name]
        return result
