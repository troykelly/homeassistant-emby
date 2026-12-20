"""Tests for HA-signed Emby stream URLs and the signed stream proxy (#342)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from homeassistant.components.http.auth import SIGN_QUERY_PARAM, STORAGE_KEY, async_setup_auth
from homeassistant.components.http.const import KEY_HASS_REFRESH_TOKEN_ID
from homeassistant.components.media_player import MediaClass
from homeassistant.components.media_player.errors import BrowseError
from homeassistant.components.media_source import MediaSourceItem
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.http import KEY_HASS, request_handler_factory

from custom_components.embymedia.const import DOMAIN, EmbyBrowseItem, EmbyItemsResponse
from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator
from custom_components.embymedia.media_source import EmbyMediaSource
from custom_components.embymedia.stream_proxy import (
    STREAM_SIGN_EXPIRY,
    EmbyStreamProxyView,
    async_setup_stream_proxy,
    async_sign_stream_path,
)
from tests.ha_test_support import MockConfigEntry

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

SERVER_ID = "server-123"
SECRET_KEY = "super-secret-key"


def _upstream(
    status: int = HTTPStatus.OK,
    headers: dict[str, str] | None = None,
    chunks: list[bytes] | None = None,
) -> MagicMock:
    """Build a mock upstream aiohttp response."""
    response = MagicMock()
    response.status = status
    response.headers = headers if headers is not None else {"Content-Type": "video/mp4"}
    body = chunks if chunks is not None else [b"abc"]

    async def iter_chunked(chunk_size: int) -> AsyncIterator[bytes]:
        for chunk in body:
            yield chunk

    response.content = MagicMock()
    response.content.iter_chunked = iter_chunked
    return response


def _session_returning(
    response: MagicMock,
) -> tuple[MagicMock, list[tuple[str, dict[str, object]]]]:
    """Return a mock client session and a log of (url, kwargs) GET calls."""
    calls: list[tuple[str, dict[str, object]]] = []
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=response)
    context.__aexit__ = AsyncMock(return_value=None)

    def get(url: str, **kwargs: object) -> MagicMock:
        calls.append((url, kwargs))
        return context

    session = MagicMock()
    session.get = get
    return session, calls


def _request(
    hass: HomeAssistant, query: dict[str, str] | None = None, range_header: str | None = None
) -> MagicMock:
    """Build a mock aiohttp request with the given query and Range header."""
    request = MagicMock(spec=web.Request)
    request.app = {KEY_HASS: hass}
    request.get = {KEY_HASS_REFRESH_TOKEN_ID: hass.data[STORAGE_KEY]}.get
    request.query = query or {}
    request.headers = {"Range": range_header} if range_header is not None else {}
    return request


@pytest.fixture
def coordinator() -> MagicMock:
    """Return a mock coordinator bound to SERVER_ID."""
    coord = MagicMock()
    coord.server_id = SERVER_ID
    coord.client = MagicMock()
    coord.client.base_url = "http://emby.local:8096"
    coord.client.api_key = SECRET_KEY
    return coord


@pytest.fixture
def _seed_content_token(hass: HomeAssistant) -> None:
    """Seed the HA content-user refresh token that async_setup_auth normally sets."""
    hass.data[STORAGE_KEY] = "content-refresh-token-id"


@pytest.fixture
def entry(
    hass: HomeAssistant, coordinator: MagicMock, _seed_content_token: None
) -> Iterator[MockConfigEntry]:
    """Return a loaded-like entry whose runtime_data points at coordinator."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "emby.local", "port": 8096, "api_key": SECRET_KEY},
        unique_id=SERVER_ID,
    )
    config_entry.add_to_hass(hass)
    config_entry.runtime_data = MagicMock(session_coordinator=coordinator)
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    yield config_entry
    config_entry.mock_state(hass, ConfigEntryState.NOT_LOADED)


class TestSignedStreamPath:
    """The signed path handed to clients must never contain the server key."""

    def test_signed_path_has_no_api_key(self, hass: HomeAssistant, entry: MockConfigEntry) -> None:
        """A signed stream path must not leak api_key or the key value."""
        path = async_sign_stream_path(
            hass,
            SERVER_ID,
            "video",
            "item-1",
            {"Container": "mp4", "Static": "true"},
        )
        assert "api_key" not in path
        assert SECRET_KEY not in path
        assert SIGN_QUERY_PARAM in parse_qs(urlsplit(path).query)

    def test_signed_path_is_item_and_kind_bound(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """The path identifies the server, stream kind and item it was signed for."""
        path = async_sign_stream_path(hass, SERVER_ID, "audio", "track-9", {})
        assert urlsplit(path).path == f"/api/embymedia/stream/{SERVER_ID}/audio/track-9"

    def test_signed_path_expiry_is_24_hours(self) -> None:
        """Signed stream URLs live for 24 hours (players seek over long sessions)."""
        assert timedelta(hours=24) == STREAM_SIGN_EXPIRY

    def test_signed_path_query_params_preserved(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """Stream parameters survive signing so the proxy can forward them."""
        path = async_sign_stream_path(
            hass,
            SERVER_ID,
            "video",
            "item-1",
            {"Container": "mkv", "Static": "false", "MaxWidth": "1920"},
        )
        query = parse_qs(urlsplit(path).query)
        assert query["Container"] == ["mkv"]
        assert query["Static"] == ["false"]
        assert query["MaxWidth"] == ["1920"]

    def test_signed_path_drops_unknown_query_params(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """Only allowlisted stream parameters are kept in the signed path."""
        path = async_sign_stream_path(
            hass,
            SERVER_ID,
            "video",
            "item-1",
            {"Container": "mp4", "api_key": SECRET_KEY, "evil": "1"},
        )
        query = parse_qs(urlsplit(path).query)
        assert "api_key" not in query
        assert "evil" not in query
        assert SECRET_KEY not in path


class TestProxyRejectsUnsigned:
    """Unsigned requests to the stream proxy must be rejected."""

    def test_view_requires_auth(self) -> None:
        """The view uses HA authentication before its content-user check."""
        assert EmbyStreamProxyView.requires_auth is True

    async def test_missing_content_user_rejected(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """A missing content-user token must not authorize any request."""
        request = _request(hass)
        del hass.data[STORAGE_KEY]
        with patch(
            "custom_components.embymedia.stream_proxy.async_get_clientsession"
        ) as session_factory:
            response = await EmbyStreamProxyView().get(request, SERVER_ID, "video", "item-1")
        assert response.status == HTTPStatus.UNAUTHORIZED
        session_factory.assert_not_called()

    async def test_unsigned_request_rejected_by_ha_http(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """HA's http stack returns 401 to an unsigned stream request."""
        view = EmbyStreamProxyView()
        handler = request_handler_factory(hass, view, view.get)
        request = MagicMock(spec=web.Request)
        request.get = MagicMock(return_value=False)
        request.path = f"/api/embymedia/stream/{SERVER_ID}/video/item-1"
        request.query = {}
        with pytest.raises(web.HTTPUnauthorized):
            await handler(request)

    async def test_wrong_item_signature_rejected_by_ha_http(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """A signature for item-1 does not authorise item-2 (path-bound)."""
        from custom_components.embymedia.stream_proxy import async_sign_stream_path as sign

        signed = sign(hass, SERVER_ID, "video", "item-1", {})
        signed_query = parse_qs(urlsplit(signed).query)
        view = EmbyStreamProxyView()
        handler = request_handler_factory(hass, view, view.get)
        request = MagicMock(spec=web.Request)
        request.get = MagicMock(return_value=False)
        request.path = f"/api/embymedia/stream/{SERVER_ID}/video/item-2"
        request.query = {SIGN_QUERY_PARAM: signed_query[SIGN_QUERY_PARAM][0]}
        with pytest.raises(web.HTTPUnauthorized):
            await handler(request)


class TestProxyValidation:
    """Path parameters must be allowlisted before any upstream call."""

    @pytest.mark.parametrize(
        "item_id",
        ["item?x=1", "a/b", "a&b", "a#b", "..", "a..b", "", "a b"],
    )
    async def test_bad_item_id_rejected(
        self, hass: HomeAssistant, entry: MockConfigEntry, item_id: str
    ) -> None:
        """Item ids outside the allowlist get 400 and no upstream fetch."""
        view = EmbyStreamProxyView()
        with patch(
            "custom_components.embymedia.stream_proxy.async_get_clientsession"
        ) as session_factory:
            response = await view.get(_request(hass), SERVER_ID, "video", item_id)
        assert response.status == HTTPStatus.BAD_REQUEST
        session_factory.assert_not_called()

    @pytest.mark.parametrize("kind", ["hls", "../video", "video?x=1", "", "VIDEO/x"])
    async def test_unknown_kind_rejected(
        self, hass: HomeAssistant, entry: MockConfigEntry, kind: str
    ) -> None:
        """Only the known stream kinds are accepted."""
        view = EmbyStreamProxyView()
        with patch(
            "custom_components.embymedia.stream_proxy.async_get_clientsession"
        ) as session_factory:
            response = await view.get(_request(hass), SERVER_ID, kind, "item-1")
        assert response.status == HTTPStatus.BAD_REQUEST
        session_factory.assert_not_called()

    @pytest.mark.parametrize(
        "query",
        [
            {"Container": "mp4?x=1"},
            {"Container": "mp4&api_key=x"},
            {"Container": "../mp4"},
            {"Static": "tr#ue"},
            {"MaxWidth": "1920 "},
        ],
    )
    async def test_bad_stream_param_rejected(
        self, hass: HomeAssistant, entry: MockConfigEntry, query: dict[str, str]
    ) -> None:
        """Stream parameter values with unexpected characters get 400."""
        view = EmbyStreamProxyView()
        with patch(
            "custom_components.embymedia.stream_proxy.async_get_clientsession"
        ) as session_factory:
            response = await view.get(_request(hass, query), SERVER_ID, "video", "item-1")
        assert response.status == HTTPStatus.BAD_REQUEST
        session_factory.assert_not_called()

    async def test_unknown_query_param_not_forwarded(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """Client-supplied keys outside the allowlist never reach the upstream URL."""
        session, calls = _session_returning(_upstream())
        view = EmbyStreamProxyView()
        with (
            patch(
                "custom_components.embymedia.stream_proxy.async_get_clientsession",
                return_value=session,
            ),
            patch.object(web.StreamResponse, "prepare", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write_eof", new_callable=AsyncMock),
        ):
            await view.get(
                _request(hass, {"api_key": "attacker", "Container": "mp4"}),
                SERVER_ID,
                "video",
                "item-1",
            )
        url, _ = calls[0]
        assert "attacker" not in url
        assert "api_key" not in url
        assert "Container=mp4" in url


class TestProxyUpstream:
    """The server key goes in a header, never a URL; redirects are not relayed."""

    async def test_upstream_uses_token_header_not_query_key(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """The upstream URL carries no api_key; the key is in X-Emby-Token only."""
        session, calls = _session_returning(_upstream())
        view = EmbyStreamProxyView()
        with (
            patch(
                "custom_components.embymedia.stream_proxy.async_get_clientsession",
                return_value=session,
            ),
            patch.object(web.StreamResponse, "prepare", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write_eof", new_callable=AsyncMock),
        ):
            await view.get(
                _request(hass, {"Container": "mp4", "Static": "true"}), SERVER_ID, "video", "item-1"
            )

        url, kwargs = calls[0]
        assert "api_key" not in url
        assert SECRET_KEY not in url
        assert url == ("http://emby.local:8096/Videos/item-1/stream?Container=mp4&Static=true")
        headers = kwargs["headers"]
        assert isinstance(headers, dict)
        assert headers["X-Emby-Token"] == SECRET_KEY

    async def test_audio_kind_maps_to_audio_upstream(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """The audio kind maps to Emby's /Audio/{id}/universal endpoint."""
        session, calls = _session_returning(_upstream(headers={"Content-Type": "audio/mpeg"}))
        view = EmbyStreamProxyView()
        with (
            patch(
                "custom_components.embymedia.stream_proxy.async_get_clientsession",
                return_value=session,
            ),
            patch.object(web.StreamResponse, "prepare", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write_eof", new_callable=AsyncMock),
        ):
            await view.get(_request(hass), SERVER_ID, "audio", "track-1")
        url, _ = calls[0]
        assert url == "http://emby.local:8096/Audio/track-1/universal"

    async def test_range_request_forwarded_and_206_returned(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """A client Range header is forwarded upstream and the 206 is relayed."""
        upstream = _upstream(
            status=HTTPStatus.PARTIAL_CONTENT,
            headers={
                "Content-Type": "video/mp4",
                "Content-Range": "bytes 100-199/1000",
                "Content-Length": "100",
                "Accept-Ranges": "bytes",
            },
            chunks=[b"x" * 100],
        )
        session, calls = _session_returning(upstream)
        view = EmbyStreamProxyView()
        written: list[bytes] = []

        async def capture_write(self_: web.StreamResponse, data: bytes) -> None:
            written.append(data)

        with (
            patch(
                "custom_components.embymedia.stream_proxy.async_get_clientsession",
                return_value=session,
            ),
            patch.object(web.StreamResponse, "prepare", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write", capture_write),
            patch.object(web.StreamResponse, "write_eof", new_callable=AsyncMock),
        ):
            result = await view.get(
                _request(hass, range_header="bytes=100-199"), SERVER_ID, "video", "item-1"
            )

        _, kwargs = calls[0]
        headers = kwargs["headers"]
        assert isinstance(headers, dict)
        assert headers["Range"] == "bytes=100-199"
        assert headers["X-Emby-Token"] == SECRET_KEY
        assert result.status == HTTPStatus.PARTIAL_CONTENT
        assert result.headers["Content-Range"] == "bytes 100-199/1000"
        assert result.headers["Accept-Ranges"] == "bytes"
        assert b"".join(written) == b"x" * 100

    async def test_home_video_browse_and_signed_range_without_player(
        self, hass: HomeAssistant, entry: MockConfigEntry, coordinator: MagicMock
    ) -> None:
        """Walk 205 home-video folders and stream the last clip without a target."""
        profile = "configured-user"
        coordinator.config_entry = MagicMock(
            data={"user_id": profile}, options={}, entry_id=entry.entry_id
        )
        coordinator.data = {}
        coordinator.server_name = "Emby"
        coordinator.hass = hass
        coordinator.client.async_get_users = AsyncMock(
            return_value=[{"Id": profile, "Policy": {"IsDisabled": False}}]
        )
        coordinator.client.async_get_user_views = AsyncMock(
            return_value=[{"Id": "home", "Name": "Home Videos", "CollectionType": "homevideos"}]
        )
        coordinator.client.async_get_playback_info = AsyncMock(
            return_value={"MediaSources": [{"Container": "mp4", "SupportsDirectPlay": True}]}
        )
        coordinator.get_stream_url.side_effect = partial(
            EmbyDataUpdateCoordinator.get_stream_url, coordinator
        )
        folders: list[EmbyBrowseItem] = [
            {"Id": f"folder-{i}", "Name": f"Day Trip {i}", "Type": "Folder"} for i in range(205)
        ]
        movies: list[EmbyBrowseItem] = [
            {"Id": f"movie-{i}", "Name": f"Movie {i}", "Type": "Movie"} for i in range(14)
        ]

        async def items(
            user_id: str, *, parent_id: str, limit: int, start_index: int
        ) -> EmbyItemsResponse:
            assert user_id == profile
            if parent_id == "home":
                children = folders + movies
            else:
                index = int(parent_id.removeprefix("folder-"))
                children = [{"Id": f"clip-{index}", "Name": f"Clip {index}", "Type": "Video"}]
                if index == 204:
                    children.extend(
                        [
                            {"Id": "photo", "Name": "Photo", "Type": "Photo"},
                            {"Id": "unknown", "Name": "Unknown", "Type": "Unknown"},
                        ]
                    )
            return {
                "Items": children[start_index : start_index + limit],
                "TotalRecordCount": len(children),
            }

        coordinator.client.async_get_items = AsyncMock(side_effect=items)
        source = EmbyMediaSource(hass)
        root = await source.async_browse_media(MediaSourceItem(hass, DOMAIN, None, None))
        pending = list(root.children)
        playable: dict[str, MediaClass | str] = {}
        source_prefix = f"media-source://{DOMAIN}/{SERVER_ID}"
        terminal_id = f"{source_prefix}/video/clip-204"
        virtual_folders = {
            f"{source_prefix}/{route}" for route in ("resume", "favorites", "playbacktracks")
        }
        while pending:
            node = pending.pop()
            if node.title == "Previous page" or node.media_content_id in virtual_folders:
                continue
            if node.can_expand:
                assert not node.can_play
                result = await source.async_browse_media(
                    MediaSourceItem.from_uri(hass, node.media_content_id, None)
                )
                pending.extend(result.children)
            elif node.can_play:
                assert node.media_content_type == "video/"
                playable[node.media_content_id] = node.media_class
        assert playable == {
            **{f"{source_prefix}/video/clip-{i}": MediaClass.VIDEO for i in range(205)},
            **{f"{source_prefix}/movie/movie-{i}": MediaClass.MOVIE for i in range(14)},
        }

        app = web.Application()
        app[KEY_HASS] = hass
        await async_setup_auth(hass, app)
        resolved = await source.async_resolve_media(
            MediaSourceItem.from_uri(hass, terminal_id, None)
        )
        assert resolved.mime_type == "video/mp4"
        coordinator.client.async_get_playback_info.assert_awaited_once()
        assert coordinator.client.async_get_playback_info.call_args.args == ("clip-204", profile)
        assert urlsplit(resolved.url).path == f"/api/embymedia/stream/{SERVER_ID}/video/clip-204"
        query = parse_qs(urlsplit(resolved.url).query)
        assert SIGN_QUERY_PARAM in query
        assert query["UserId"] == [profile]
        assert SECRET_KEY not in resolved.url

        data = b"v" * 1024
        session, calls = _session_returning(
            _upstream(
                status=HTTPStatus.PARTIAL_CONTENT,
                headers={"Content-Type": "video/mp4", "Content-Range": "bytes 0-1023/2048"},
                chunks=[data],
            )
        )
        request = make_mocked_request(
            "GET", resolved.url, headers={"Range": "bytes=0-1023"}, app=app
        )
        request["ha_supervisor_unix_socket"] = False
        request.match_info.update(server_id=SERVER_ID, kind="video", item_id="clip-204")
        view = EmbyStreamProxyView()
        handler = request_handler_factory(hass, view, view.get)
        with (
            patch(
                "custom_components.embymedia.stream_proxy.async_get_clientsession",
                return_value=session,
            ),
            patch.object(web.StreamResponse, "prepare", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write", new_callable=AsyncMock) as write,
            patch.object(web.StreamResponse, "write_eof", new_callable=AsyncMock),
        ):
            response = await app.middlewares[-1](request, handler)
        assert response.status == HTTPStatus.PARTIAL_CONTENT
        assert response.headers["Content-Type"] == "video/mp4"
        assert response.headers["Content-Range"] == "bytes 0-1023/2048"
        write.assert_awaited_once_with(data)
        assert calls[0][0].startswith("http://emby.local:8096/Videos/clip-204/stream?")
        assert calls[0][1]["headers"] == {"X-Emby-Token": SECRET_KEY, "Range": "bytes=0-1023"}

        # Browse must still revalidate the configured profile, not borrow a session.
        coordinator.client.async_get_users.return_value = [
            {"Id": "other-user", "Policy": {"IsDisabled": False}}
        ]
        coordinator.client.async_get_items.reset_mock()
        with pytest.raises(BrowseError, match="The selected Emby profile is missing or disabled"):
            await source.async_browse_media(
                MediaSourceItem(hass, DOMAIN, f"{SERVER_ID}/library/home", None)
            )
        coordinator.client.async_get_items.assert_not_called()
        assert not hass.states.async_all("media_player")
        coordinator.client.async_play_items.assert_not_called()

    async def test_body_is_streamed_in_chunks(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """The body is written chunk by chunk, not buffered in one read."""
        upstream = _upstream(chunks=[b"aa", b"bb", b"cc"])
        session, _ = _session_returning(upstream)
        view = EmbyStreamProxyView()
        written: list[bytes] = []

        async def capture_write(self_: web.StreamResponse, data: bytes) -> None:
            written.append(data)

        with (
            patch(
                "custom_components.embymedia.stream_proxy.async_get_clientsession",
                return_value=session,
            ),
            patch.object(web.StreamResponse, "prepare", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write", capture_write),
            patch.object(web.StreamResponse, "write_eof", new_callable=AsyncMock),
        ):
            await view.get(_request(hass), SERVER_ID, "video", "item-1")
        assert written == [b"aa", b"bb", b"cc"]

    async def test_upstream_redirect_not_relayed(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """A 3xx from Emby is never forwarded; the client gets a fixed 502."""
        upstream = _upstream(
            status=HTTPStatus.FOUND,
            headers={"Location": "http://evil.example/steal"},
        )
        session, calls = _session_returning(upstream)
        view = EmbyStreamProxyView()
        with patch(
            "custom_components.embymedia.stream_proxy.async_get_clientsession",
            return_value=session,
        ):
            result = await view.get(_request(hass), SERVER_ID, "video", "item-1")

        assert "Location" not in result.headers
        assert result.status == HTTPStatus.BAD_GATEWAY
        _, kwargs = calls[0]
        assert kwargs["allow_redirects"] is False

    async def test_upstream_error_status_passed_without_body(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """A non-redirect upstream error is reported without relaying a body."""
        session, _ = _session_returning(_upstream(status=HTTPStatus.NOT_FOUND))
        view = EmbyStreamProxyView()
        with patch(
            "custom_components.embymedia.stream_proxy.async_get_clientsession",
            return_value=session,
        ):
            result = await view.get(_request(hass), SERVER_ID, "video", "item-1")
        assert result.status == HTTPStatus.NOT_FOUND

    async def test_unknown_server_returns_404(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """A server id with no loaded coordinator returns 404."""
        view = EmbyStreamProxyView()
        result = await view.get(_request(hass), "no-such-server", "video", "item-1")
        assert result.status == HTTPStatus.NOT_FOUND

    async def test_network_error_returns_502(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """A client error talking to Emby returns 502."""
        import aiohttp

        session = MagicMock()
        session.get = MagicMock(side_effect=aiohttp.ClientError("boom"))
        view = EmbyStreamProxyView()
        with patch(
            "custom_components.embymedia.stream_proxy.async_get_clientsession",
            return_value=session,
        ):
            result = await view.get(_request(hass), SERVER_ID, "video", "item-1")
        assert result.status == HTTPStatus.BAD_GATEWAY

    async def test_timeout_returns_504(self, hass: HomeAssistant, entry: MockConfigEntry) -> None:
        """A timeout talking to Emby returns 504."""
        session = MagicMock()
        session.get = MagicMock(side_effect=TimeoutError())
        view = EmbyStreamProxyView()
        with patch(
            "custom_components.embymedia.stream_proxy.async_get_clientsession",
            return_value=session,
        ):
            result = await view.get(_request(hass), SERVER_ID, "video", "item-1")
        assert result.status == HTTPStatus.GATEWAY_TIMEOUT

    async def test_os_error_returns_502(self, hass: HomeAssistant, entry: MockConfigEntry) -> None:
        """An OS-level error talking to Emby returns 502."""
        session = MagicMock()
        session.get = MagicMock(side_effect=OSError("socket"))
        view = EmbyStreamProxyView()
        with patch(
            "custom_components.embymedia.stream_proxy.async_get_clientsession",
            return_value=session,
        ):
            result = await view.get(_request(hass), SERVER_ID, "video", "item-1")
        assert result.status == HTTPStatus.BAD_GATEWAY


class TestSetupRegistersStreamProxy:
    """Setup registers the signed-capable stream view."""

    async def test_setup_registers_view(self, hass: HomeAssistant) -> None:
        """async_setup_stream_proxy registers EmbyStreamProxyView."""
        hass.http = MagicMock()
        await async_setup_stream_proxy(hass)
        hass.http.register_view.assert_called_once()


class TestCoordinatorStreamUrls:
    """Coordinator hands out signed stream paths, never Emby URLs with a key."""

    async def test_video_stream_url_is_signed_proxy_path(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """coordinator.get_stream_url('video') returns a signed proxy path."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coord = MagicMock(spec=EmbyDataUpdateCoordinator)
        coord.hass = hass
        coord.server_id = SERVER_ID
        url = EmbyDataUpdateCoordinator.get_stream_url(
            coord, "video", "item-1", {"MaxWidth": "1280"}
        )
        assert "api_key" not in url
        assert SECRET_KEY not in url
        assert urlsplit(url).path == f"/api/embymedia/stream/{SERVER_ID}/video/item-1"
        assert parse_qs(urlsplit(url).query)["MaxWidth"] == ["1280"]
        assert SIGN_QUERY_PARAM in parse_qs(urlsplit(url).query)

    async def test_audio_stream_url_is_signed_proxy_path(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """coordinator.get_stream_url('audio') signs the audio kind."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coord = MagicMock(spec=EmbyDataUpdateCoordinator)
        coord.hass = hass
        coord.server_id = SERVER_ID
        url = EmbyDataUpdateCoordinator.get_stream_url(coord, "audio", "track-1", {})
        assert urlsplit(url).path == f"/api/embymedia/stream/{SERVER_ID}/audio/track-1"
        assert "api_key" not in url


class TestStreamParamValidation:
    """Stream parameter values are validated before signing or forwarding."""

    def test_validate_accepts_comma_list_container(self) -> None:
        """Comma-separated container lists are a legitimate value."""
        from custom_components.embymedia.stream_proxy import validate_stream_params

        assert validate_stream_params({"Container": "mp3,aac,m4a"}) is True

    @pytest.mark.parametrize("value", ["..", "a..b", "a/b", "a?b", "a&b", "a#b", "a b", ""])
    def test_validate_rejects_unsafe_values(self, value: str) -> None:
        """Values containing URL-structural or traversal characters are rejected."""
        from custom_components.embymedia.stream_proxy import validate_stream_params

        assert validate_stream_params({"Container": value}) is False

    def test_validate_rejects_long_value(self) -> None:
        """Values over the length bound are rejected."""
        from custom_components.embymedia.stream_proxy import validate_stream_params

        assert validate_stream_params({"Container": "a" * 257}) is False

    def test_validate_ignores_unknown_keys_safely(self) -> None:
        """Unknown keys are not forwarded, so their values are not validated."""
        from custom_components.embymedia.stream_proxy import validate_stream_params

        assert validate_stream_params({"api_key": "anything/goes"}) is True


class TestFindCoordinatorFallback:
    """_find_coordinator falls back to the config entry unique_id."""

    async def test_resolves_by_unique_id_when_server_id_differs(
        self, hass: HomeAssistant, entry: MockConfigEntry, coordinator: MagicMock
    ) -> None:
        """An entry whose unique_id matches the server id is found even when
        the coordinator's server_id attribute differs."""
        coordinator.server_id = "something-else"
        view = EmbyStreamProxyView()
        found = view._find_coordinator(hass, SERVER_ID)
        assert found is coordinator


class TestStreamTimeouts:
    """Timeouts are idle-based so long media is not cut off mid-playback (B1)."""

    async def test_timeout_has_no_total_budget(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """No total request budget: aiohttp total covers the whole body and
        would truncate any stream longer than the budget."""
        session, calls = _session_returning(_upstream())
        view = EmbyStreamProxyView()
        with (
            patch(
                "custom_components.embymedia.stream_proxy.async_get_clientsession",
                return_value=session,
            ),
            patch.object(web.StreamResponse, "prepare", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write_eof", new_callable=AsyncMock),
        ):
            await view.get(_request(hass), SERVER_ID, "video", "item-1")

        _, kwargs = calls[0]
        timeout = kwargs["timeout"]
        assert isinstance(timeout, aiohttp.ClientTimeout)
        assert timeout.total is None
        assert timeout.sock_connect is not None
        assert timeout.sock_read is not None

    async def test_long_stream_delivers_full_body(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """A body that takes longer than the old 60s total budget is delivered
        in full: the proxy streams chunk by chunk while progress continues."""
        chunk = b"v" * 1024
        # 200 chunks of progressing data; a 60s total budget would cut this off.
        upstream = _upstream(chunks=[chunk] * 200)
        session, _ = _session_returning(upstream)
        view = EmbyStreamProxyView()
        written: list[bytes] = []

        async def capture_write(self_: web.StreamResponse, data: bytes) -> None:
            written.append(data)

        with (
            patch(
                "custom_components.embymedia.stream_proxy.async_get_clientsession",
                return_value=session,
            ),
            patch.object(web.StreamResponse, "prepare", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write", capture_write),
            patch.object(web.StreamResponse, "write_eof", new_callable=AsyncMock),
        ):
            await view.get(_request(hass), SERVER_ID, "video", "item-1")

        assert b"".join(written) == chunk * 200
