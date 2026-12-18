"""Exercise signed streams through the Home Assistant HTTP server (#610)."""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch
from urllib.parse import parse_qs, urlsplit

from homeassistant.components.http.auth import async_sign_path
from homeassistant.components.media_source import async_resolve_media
from homeassistant.config_entries import ConfigEntryState
from homeassistant.setup import async_setup_component

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import (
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


async def test_profiled_movie_resolves_to_signed_range_stream(
    hass: HomeAssistant,
    hass_client_no_auth: Callable[[], Awaitable[TestClient[web.Request, web.Application]]],
) -> None:
    """Resolve a movie without a player and use the resulting HA-signed URL."""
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
            CONF_ENABLE_DISCOVERY_SENSORS: False,
            CONF_ENABLE_WEBSOCKET: False,
            CONF_VIDEO_CONTAINER: "mp4",
        },
    )
    entry.add_to_hass(hass)
    body = b"v" * 1024
    session, calls = _session_returning(
        _upstream(
            status=HTTPStatus.PARTIAL_CONTENT,
            headers={
                "Content-Type": "video/mp4",
                "Content-Range": "bytes 0-1023/4096",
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
                    {"Id": "source-1", "Container": "mp4", "SupportsDirectPlay": True}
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
        assert resolved.mime_type == "video/mp4"
        assert resolved.url.startswith("/api/embymedia/stream/movie-server/video/movie-1?")
        assert "authSig" in parse_qs(urlsplit(resolved.url).query)
        assert client.async_get_playback_info.call_args.args == ("movie-1", "movie-profile")

        http_client = await hass_client_no_auth()
        async with http_client.get(resolved.url, headers=RANGE_HEADER) as response:
            assert response.status == HTTPStatus.PARTIAL_CONTENT
            assert response.headers["Content-Range"] == "bytes 0-1023/4096"
            assert response.headers["Content-Type"] == resolved.mime_type
            assert await response.read() == body

        [(upstream_url, kwargs)] = calls
        upstream = urlsplit(upstream_url)
        assert (
            upstream._replace(query="").geturl() == "http://emby.local:8096/Videos/movie-1/stream"
        )
        assert parse_qs(upstream.query) == {
            "Container": ["mp4"],
            "Static": ["true"],
            "UserId": ["movie-profile"],
            "PlaySessionId": ["movie-session"],
        }
        assert kwargs["headers"] == {**RANGE_HEADER, "X-Emby-Token": "movie-key"}
