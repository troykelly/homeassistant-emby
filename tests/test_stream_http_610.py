"""Exercise signed streams through the Home Assistant HTTP server (#610)."""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus
from struct import pack
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from homeassistant.components.http.auth import async_sign_path
from homeassistant.components.media_source import async_resolve_media
from homeassistant.config_entries import ConfigEntryState
from homeassistant.setup import async_setup_component

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import (
    CONF_DIRECT_PLAY,
    CONF_ENABLE_DISCOVERY_SENSORS,
    CONF_ENABLE_WEBSOCKET,
    CONF_USER_ID,
    CONF_VIDEO_CONTAINER,
    DOMAIN,
)
from custom_components.embymedia.stream_proxy import EmbyStreamProxyView, async_sign_stream_path
from tests.conftest import setup_mock_emby_client
from tests.ha_test_support import MockConfigEntry
from tests.test_stream_signed import _session_returning, _upstream

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from aiohttp import web
    from aiohttp.test_utils import TestClient
    from homeassistant.core import HomeAssistant

SERVER_IDS = ("first-server", "second-server")
RANGE_HEADER = {"Range": "bytes=0-1023"}


def _box(kind: bytes, payload: bytes) -> bytes:
    return pack(">I4s", len(payload) + 8, kind) + payload


def _mp4(duration: int = 0) -> bytes:
    mdhd = _box(b"mdhd", pack(">6I", 0, 0, 0, 90000, duration, 0))
    track = _box(b"trak", _box(b"mdia", mdhd))
    return (
        _box(b"ftyp", b"isom\0\0\0\0isom")
        + _box(b"moov", track + _box(b"mvex", _box(b"trex", bytes(24))))
        + _box(b"moof", b"")
        + _box(b"mdat", b"video")
    )


async def test_signed_stream_route_lifecycle(
    hass: HomeAssistant,
    hass_client_no_auth: Callable[[], Awaitable[TestClient[web.Request, web.Application]]],
    hass_access_token: str,
) -> None:
    """Register one authenticated route and resolve only currently loaded entries."""
    entries = [
        MockConfigEntry(
            domain=DOMAIN,
            unique_id=server_id,
            data={"host": f"{server_id}.local", "port": 8096, "api_key": f"{server_id}-key"},
            options={CONF_ENABLE_DISCOVERY_SENSORS: False, CONF_ENABLE_WEBSOCKET: False},
        )
        for server_id in SERVER_IDS
    ]
    for entry in entries:
        entry.add_to_hass(hass)
    first, second = entries

    body = b"x" * 1024
    content_range = "bytes 0-1023/4096"
    session, calls = _session_returning(
        _upstream(
            status=HTTPStatus.PARTIAL_CONTENT,
            headers={
                "Content-Type": "audio/mpeg",
                "Content-Range": content_range,
                "Content-Length": str(len(body)),
            },
            chunks=[body],
        )
    )

    with (
        patch("custom_components.embymedia.EmbyClient", autospec=True) as emby_client,
        patch(
            "custom_components.embymedia.stream_proxy.async_get_clientsession", return_value=session
        ),
    ):
        clients: dict[str, MagicMock] = {}
        for server_id in SERVER_IDS:
            client = setup_mock_emby_client(
                create_autospec(EmbyClient, instance=True),
                {"Id": server_id, "ServerName": server_id, "Version": "4.10.2.0"},
            )
            client.base_url = f"http://{server_id}.local:8096"
            client.api_key = f"{server_id}-key"
            clients[f"{server_id}.local"] = client

        def client_for_host(*, host: str, **kwargs: object) -> MagicMock:
            return clients[host]

        emby_client.side_effect = client_for_host

        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()
        assert first.state is second.state is ConfigEntryState.LOADED

        # On versions that retain the legacy application key, test without it.
        if "hass" in hass.http.app:
            del hass.http.app["hass"]
        http_client = await hass_client_no_auth()
        signed = async_sign_stream_path(hass, SERVER_IDS[0], "audio", "track-1", {"Static": "true"})
        unsigned = urlsplit(signed).path

        async with http_client.get(signed, headers=RANGE_HEADER) as response:
            assert response.status == HTTPStatus.PARTIAL_CONTENT
            assert response.headers["Content-Range"] == content_range
            assert response.headers["Accept-Ranges"] == "bytes"
            assert response.headers["Content-Type"] == "audio/mpeg"
            assert await response.read() == body

        for invalid in (unsigned, signed.replace("track-1", "track-2"), f"{signed}&Static=false"):
            async with http_client.get(invalid, headers=RANGE_HEADER) as response:
                assert response.status == HTTPStatus.UNAUTHORIZED

        bearer_headers = {**RANGE_HEADER, "Authorization": f"Bearer {hass_access_token}"}
        arbitrary = f"{unsigned.replace('track-1', 'other-item')}?UserId=other-profile"
        for bearer_path in (arbitrary, f"{arbitrary}&authSig=not-a-signature", signed):
            async with http_client.get(bearer_path, headers=bearer_headers) as response:
                assert response.status == HTTPStatus.UNAUTHORIZED

        # HA also signs paths as the requesting user via auth/sign_path. That
        # signature passes HA authentication but must not authorize an Emby stream.
        refresh_token = hass.auth.async_validate_access_token(hass_access_token)
        assert refresh_token is not None
        user_signed = async_sign_path(
            hass, arbitrary, timedelta(minutes=1), refresh_token_id=refresh_token.id
        )
        async with http_client.get(user_signed, headers=RANGE_HEADER) as response:
            assert response.status == HTTPStatus.UNAUTHORIZED
        assert len(calls) == 1

        # Sign the extra fields with HA to exercise filtering inside the actual view.
        with_extra_fields = async_sign_path(
            hass,
            f"{unsigned}?Static=true&api_key=ignored&access_token=ignored&X-Emby-Token=ignored",
            timedelta(minutes=1),
            use_content_user=True,
        )
        async with http_client.get(with_extra_fields, headers=RANGE_HEADER) as response:
            assert response.status == HTTPStatus.PARTIAL_CONTENT
            assert await response.read() == body

        for server_id, kind, params, status in (
            (SERVER_IDS[0], "invalid", {}, HTTPStatus.BAD_REQUEST),
            (SERVER_IDS[0], "audio", {"Static": "../bad"}, HTTPStatus.BAD_REQUEST),
            ("unknown", "audio", {}, HTTPStatus.NOT_FOUND),
        ):
            path = async_sign_stream_path(hass, server_id, kind, "track-1", params)
            async with http_client.get(path, headers=RANGE_HEADER) as response:
                assert response.status == status
        assert len(calls) == 2

        unsafe_source = async_sign_stream_path(
            hass, SERVER_IDS[0], "video", "movie-1", {"MediaSourceId": "../bad"}
        )
        async with http_client.get(unsafe_source, headers=RANGE_HEADER) as response:
            assert response.status == HTTPStatus.BAD_REQUEST
        assert len(calls) == 2

        assert await hass.config_entries.async_reload(first.entry_id)
        assert first.state is ConfigEntryState.LOADED
        async with http_client.get(signed, headers=RANGE_HEADER) as response:
            assert response.status == HTTPStatus.PARTIAL_CONTENT
            assert await response.read() == body
        assert (
            sum(
                route.resource.canonical == EmbyStreamProxyView.url and route.method == "GET"
                for route in hass.http.app.router.routes()
            )
            == 1
        )

        stale_runtime_data = first.runtime_data
        assert await hass.config_entries.async_unload(first.entry_id)
        async with http_client.get(signed, headers=RANGE_HEADER) as response:
            assert response.status == HTTPStatus.NOT_FOUND
        # An entry outside LOADED must not serve media even if it has runtime data.
        first.runtime_data = stale_runtime_data
        async with http_client.get(signed, headers=RANGE_HEADER) as response:
            assert response.status == HTTPStatus.NOT_FOUND
        assert len(calls) == 3
        for url, kwargs in calls:
            assert url == "http://first-server.local:8096/Audio/track-1/universal?Static=true"
            assert kwargs["headers"] == {**RANGE_HEADER, "X-Emby-Token": "first-server-key"}

        signed_second = async_sign_stream_path(hass, SERVER_IDS[1], "audio", "track-1", {})
        async with http_client.get(signed_second, headers=RANGE_HEADER) as response:
            assert response.status == HTTPStatus.PARTIAL_CONTENT
            assert await response.read() == body
        assert calls[-1][0] == "http://second-server.local:8096/Audio/track-1/universal"
        assert calls[-1][1]["headers"] == {**RANGE_HEADER, "X-Emby-Token": "second-server-key"}


@pytest.mark.parametrize(
    ("direct", "upstream_type", "container", "mime", "status", "browser_range", "patch_duration"),
    [
        (True, None, "mkv", "video/x-matroska", 206, "bytes=0-1023", False),
        (True, "application/octet-stream", "mkv", "video/x-matroska", 206, "bytes=0-1023", False),
        (True, "video/x-matroska", "mkv", "video/x-matroska", 200, "bytes=0-", False),
        (False, None, "mp4", "video/mp4", 206, "bytes=0-", False),
        (False, None, "mp4", "video/mp4", 200, "bytes=0-", True),
        (False, "video/mp4", "mp4", "video/mp4", 200, None, True),
        (False, "video/webm", "mp4", "video/mp4", 200, None, False),
        (False, None, "mp4", "video/mp4", 200, "bytes=8-", False),
    ],
)
async def test_profiled_movie_resolves_to_signed_range_stream(
    hass: HomeAssistant,
    hass_client_no_auth: Callable[[], Awaitable[TestClient[web.Request, web.Application]]],
    direct: bool,
    upstream_type: str | None,
    container: str,
    mime: str,
    status: int,
    browser_range: str | None,
    patch_duration: bool,
) -> None:
    """Carry the selected source and output container into a signed Range request."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="movie-server",
        data={
            "host": "emby.local",
            "port": 8096,
            "api_key": "movie-key",
            CONF_USER_ID: "movie-profile",
        },
        options={
            CONF_DIRECT_PLAY: direct,
            CONF_ENABLE_DISCOVERY_SENSORS: False,
            CONF_ENABLE_WEBSOCKET: False,
            CONF_VIDEO_CONTAINER: "mp4",
        },
    )
    entry.add_to_hass(hass)
    body = _mp4()
    range_headers = {"Range": browser_range} if browser_range else {}
    upstream_headers = {"Content-Length": str(len(body))}
    if status == HTTPStatus.PARTIAL_CONTENT:
        upstream_headers["Content-Range"] = f"bytes 0-{len(body) - 1}/4096"
    if upstream_type:
        upstream_headers["Content-Type"] = upstream_type
    session, calls = _session_returning(
        _upstream(
            status=HTTPStatus(status),
            headers=upstream_headers,
            chunks=[body[i : i + 7] for i in range(0, len(body), 7)],
        )
    )

    with (
        patch("custom_components.embymedia.EmbyClient", autospec=True) as emby_client,
        patch(
            "custom_components.embymedia.stream_proxy.async_get_clientsession", return_value=session
        ),
    ):
        client = setup_mock_emby_client(
            emby_client.return_value,
            {"Id": "movie-server", "ServerName": "Movie Server", "Version": "4.10.2.0"},
        )
        client.base_url = "http://emby.local:8096"
        client.api_key = "movie-key"
        client.async_get_users = AsyncMock(return_value=[{"Id": "movie-profile", "Name": "Movie"}])
        client.async_get_playback_info = AsyncMock(
            return_value={
                "MediaSources": [
                    {"Id": "unusable-first", "Container": "mp4", "RunTimeTicks": 60000000},
                    {
                        "Id": "chosen-source",
                        "Container": "mkv",
                        "RunTimeTicks": 80000000,
                        "SupportsDirectPlay": True,
                        "SupportsTranscoding": True,
                        "DirectStreamUrl": "https://other.invalid/not-the-stream",
                        "TranscodingUrl": "https://other.invalid/not-the-stream",
                    },
                ],
                "PlaySessionId": "movie-session",
            }
        )

        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        if "hass" in hass.http.app:
            del hass.http.app["hass"]

        resolved = await async_resolve_media(
            hass, f"media-source://{DOMAIN}/movie-server/movie/movie-1", None
        )
        assert resolved.mime_type == mime
        assert resolved.url.startswith("/api/embymedia/stream/movie-server/video/movie-1?")
        signed_query = parse_qs(urlsplit(resolved.url).query)
        assert "authSig" in signed_query
        assert "movie-key" not in resolved.url
        assert signed_query["MediaSourceId"] == ["chosen-source"]
        assert signed_query["Container"] == [container]
        assert signed_query.get("EmbyDurationTicks") == (None if direct else ["80000000"])
        assert client.async_get_playback_info.call_args.args == ("movie-1", "movie-profile")

        http_client = await hass_client_no_auth()
        tampered = resolved.url.replace("chosen-source", "different-source")
        async with http_client.get(tampered, headers=RANGE_HEADER) as response:
            assert response.status == HTTPStatus.UNAUTHORIZED
        if not direct:
            tampered = resolved.url.replace("80000000", "90000000")
            async with http_client.get(tampered, headers=range_headers) as response:
                assert response.status == HTTPStatus.UNAUTHORIZED

        async with http_client.get(resolved.url, headers=range_headers) as response:
            assert response.status == status
            assert response.headers.get("Content-Range") == upstream_headers.get("Content-Range")
            assert response.headers["Content-Length"] == str(len(body))
            assert response.headers["Content-Type"] == (
                mime if upstream_type in (None, "application/octet-stream") else upstream_type
            )
            assert await response.read() == (_mp4(720000) if patch_duration else body)

        [(upstream_url, kwargs)] = calls
        upstream = urlsplit(upstream_url)
        assert (
            upstream._replace(query="").geturl() == "http://emby.local:8096/Videos/movie-1/stream"
        )
        expected_query = {
            "Container": [container],
            "MediaSourceId": ["chosen-source"],
            "Static": [str(direct).lower()],
            "UserId": ["movie-profile"],
            "PlaySessionId": ["movie-session"],
        }
        if not direct:
            expected_query.update(VideoCodec=["h264"], AudioCodec=["aac"])
        assert parse_qs(upstream.query) == expected_query
        assert kwargs["headers"] == {**range_headers, "X-Emby-Token": "movie-key"}
        client.async_get_playback_info.assert_awaited_once()
