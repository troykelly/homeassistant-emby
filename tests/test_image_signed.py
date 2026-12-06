"""Tests for HA-signed Emby image URLs and the signed image proxy (#342)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from aiohttp import web
from homeassistant.components.http.auth import SIGN_QUERY_PARAM
from homeassistant.helpers.http import request_handler_factory
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.embymedia.const import DOMAIN
from custom_components.embymedia.image_proxy import (
    IMAGE_SIGN_EXPIRY,
    EmbyImageProxyView,
    async_setup_image_proxy,
    async_sign_image_path,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

SERVER_ID = "server-123"


def _stream_response(status: int = HTTPStatus.OK) -> MagicMock:
    """Build a mock upstream aiohttp response."""
    response = MagicMock()
    response.status = status
    response.headers = {"Content-Type": "image/jpeg"}

    async def iter_chunked(chunk_size: int) -> AsyncIterator[bytes]:
        yield b"img"

    response.content = MagicMock()
    response.content.iter_chunked = iter_chunked
    response.content.read = AsyncMock(return_value=b"img")
    response.read = AsyncMock(return_value=b"img")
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


@pytest.fixture
def coordinator() -> MagicMock:
    """Return a mock coordinator bound to SERVER_ID."""
    coord = MagicMock()
    coord.server_id = SERVER_ID
    coord.client = MagicMock()
    coord.client.base_url = "http://emby.local:8096"
    coord.client.api_key = "super-secret-key"
    return coord


@pytest.fixture
def _seed_content_token(hass: HomeAssistant) -> None:
    """Seed the HA content-user refresh token that async_setup_auth normally sets."""
    hass.data["http.auth"] = "content-refresh-token-id"


@pytest.fixture
def entry(
    hass: HomeAssistant, coordinator: MagicMock, _seed_content_token: None
) -> MockConfigEntry:
    """Return a loaded-like entry whose runtime_data points at coordinator."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "emby.local", "port": 8096, "api_key": "super-secret-key"},
        unique_id=SERVER_ID,
    )
    config_entry.add_to_hass(hass)
    config_entry.runtime_data = MagicMock(session_coordinator=coordinator)
    return config_entry


class TestSignedImagePath:
    """The signed path handed to clients must never contain the server key."""

    def test_signed_path_has_no_api_key(self, hass: HomeAssistant, entry: MockConfigEntry) -> None:
        """A signed image path must not leak api_key."""
        path = async_sign_image_path(
            hass,
            SERVER_ID,
            "item-1",
            "Primary",
            {"tag": "abc", "maxWidth": "300"},
        )
        assert "api_key" not in path
        assert "super-secret-key" not in path
        assert SIGN_QUERY_PARAM in parse_qs(urlsplit(path).query)

    def test_signed_path_is_item_and_type_bound(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """The path identifies the item and image type it was signed for."""
        path = async_sign_image_path(hass, SERVER_ID, "item-1", "Backdrop", {})
        assert urlsplit(path).path == (f"/api/embymedia/image/{SERVER_ID}/item-1/Backdrop")

    def test_signed_path_expiry_is_one_hour(self) -> None:
        """Signed image URLs expire after one hour."""
        assert timedelta(hours=1) == IMAGE_SIGN_EXPIRY

    def test_signed_path_query_params_preserved(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """Dimension/tag params survive signing so the proxy can forward them."""
        path = async_sign_image_path(
            hass, SERVER_ID, "item-1", "Primary", {"maxWidth": "300", "tag": "abc"}
        )
        query = parse_qs(urlsplit(path).query)
        assert query["maxWidth"] == ["300"]
        assert query["tag"] == ["abc"]


class TestProxyRejectsUnsigned:
    """Unsigned requests to the proxy must be rejected."""

    def test_view_requires_auth(self) -> None:
        """The view requires HA auth, which accepts a valid signature only."""
        assert EmbyImageProxyView.requires_auth is True

    async def test_unsigned_request_rejected_by_ha_http(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """HA's http stack returns 401 to an unsigned proxy request."""
        view = EmbyImageProxyView()
        view.hass = hass
        handler = request_handler_factory(hass, view, view.get)
        request = MagicMock(spec=web.Request)
        request.get = MagicMock(return_value=False)
        request.path = f"/api/embymedia/image/{SERVER_ID}/item-1/Primary"
        request.query = {}
        with pytest.raises(web.HTTPUnauthorized):
            await handler(request)


class TestProxyValidation:
    """item_id and image_type must be allowlisted before any upstream call."""

    @pytest.mark.parametrize(
        "image_type",
        ["Primary?x=1", "../Primary", "Primary/..", "Pri&mary", "Pri#mary", "", "x y"],
    )
    async def test_bad_image_type_rejected(
        self, hass: HomeAssistant, entry: MockConfigEntry, image_type: str
    ) -> None:
        """Image types outside the allowlist get 400 and no upstream fetch."""
        view = EmbyImageProxyView()
        view.hass = hass
        request = MagicMock(spec=web.Request)
        request.query = {}
        with patch(
            "custom_components.embymedia.image_proxy.async_get_clientsession"
        ) as session_factory:
            response = await view.get(request, SERVER_ID, "item-1", image_type)
        assert response.status == HTTPStatus.BAD_REQUEST
        session_factory.assert_not_called()

    @pytest.mark.parametrize(
        "item_id",
        ["item?x=1", "a/b", "a&b", "a#b", "..", "a..b", "", "a b"],
    )
    async def test_bad_item_id_rejected(
        self, hass: HomeAssistant, entry: MockConfigEntry, item_id: str
    ) -> None:
        """Item ids outside the allowlist get 400 and no upstream fetch."""
        view = EmbyImageProxyView()
        view.hass = hass
        request = MagicMock(spec=web.Request)
        request.query = {}
        with patch(
            "custom_components.embymedia.image_proxy.async_get_clientsession"
        ) as session_factory:
            response = await view.get(request, SERVER_ID, item_id, "Primary")
        assert response.status == HTTPStatus.BAD_REQUEST
        session_factory.assert_not_called()


class TestProxyUpstream:
    """The server key goes in a header, never a URL; redirects are not relayed."""

    async def test_upstream_uses_token_header_not_query_key(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """The upstream URL carries no api_key; the key is in X-Emby-Token."""
        response = _stream_response()
        session, calls = _session_returning(response)
        view = EmbyImageProxyView()
        view.hass = hass
        request = MagicMock(spec=web.Request)
        request.query = {"maxWidth": "300"}
        with (
            patch(
                "custom_components.embymedia.image_proxy.async_get_clientsession",
                return_value=session,
            ),
            patch.object(web.StreamResponse, "prepare", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write_eof", new_callable=AsyncMock),
        ):
            await view.get(request, SERVER_ID, "item-1", "Primary")

        url, kwargs = calls[0]
        assert "api_key" not in url
        assert "super-secret-key" not in url
        assert url == "http://emby.local:8096/Items/item-1/Images/Primary?maxWidth=300"
        headers = kwargs["headers"]
        assert isinstance(headers, dict)
        assert headers["X-Emby-Token"] == "super-secret-key"

    async def test_upstream_redirect_not_relayed(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """A 3xx from Emby is never forwarded to the client as a Location."""
        response = _stream_response(status=HTTPStatus.FOUND)
        response.headers = {
            "Content-Type": "text/html",
            "Location": "http://evil.example/steal",
        }
        response.read = AsyncMock(return_value=b"")
        session, calls = _session_returning(response)
        view = EmbyImageProxyView()
        view.hass = hass
        request = MagicMock(spec=web.Request)
        request.query = {}
        with patch(
            "custom_components.embymedia.image_proxy.async_get_clientsession",
            return_value=session,
        ):
            result = await view.get(request, SERVER_ID, "item-1", "Primary")

        assert "Location" not in result.headers
        assert result.status == HTTPStatus.BAD_GATEWAY
        _, kwargs = calls[0]
        assert kwargs["allow_redirects"] is False


class TestSetupStillRegisters:
    """Setup still registers the signed-capable view."""

    async def test_setup_registers_view(self, hass: HomeAssistant) -> None:
        """async_setup_image_proxy registers EmbyImageProxyView."""
        hass.http = MagicMock()
        await async_setup_image_proxy(hass)
        hass.http.register_view.assert_called_once()


class TestCoordinatorSignedImageUrl:
    """Coordinator hands out signed proxy paths, never Emby URLs with a key."""

    async def test_coordinator_image_url_is_signed_proxy_path(
        self, hass: HomeAssistant, entry: MockConfigEntry
    ) -> None:
        """coordinator.get_image_url returns a signed proxy path."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coord = MagicMock(spec=EmbyDataUpdateCoordinator)
        coord.hass = hass
        coord.server_id = SERVER_ID
        url = EmbyDataUpdateCoordinator.get_image_url(
            coord, "item-1", image_type="Primary", max_width=300, tag="abc"
        )
        assert "api_key" not in url
        assert "super-secret-key" not in url
        assert urlsplit(url).path == f"/api/embymedia/image/{SERVER_ID}/item-1/Primary"
        query = parse_qs(urlsplit(url).query)
        assert query["maxWidth"] == ["300"]
        assert query["tag"] == ["abc"]
        assert SIGN_QUERY_PARAM in query


class TestCoordinatorSignedImageUrlParams:
    """Every optional parameter path of coordinator.get_image_url is covered."""

    async def test_max_height_forwarded(self, hass: HomeAssistant, entry: MockConfigEntry) -> None:
        """maxHeight is forwarded into the signed path."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coord = MagicMock(spec=EmbyDataUpdateCoordinator)
        coord.hass = hass
        coord.server_id = SERVER_ID
        url = EmbyDataUpdateCoordinator.get_image_url(coord, "item-1", max_height=450)
        assert parse_qs(urlsplit(url).query)["maxHeight"] == ["450"]

    async def test_no_optional_params(self, hass: HomeAssistant, entry: MockConfigEntry) -> None:
        """With no optional params the signed path still carries only authSig."""
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        coord = MagicMock(spec=EmbyDataUpdateCoordinator)
        coord.hass = hass
        coord.server_id = SERVER_ID
        url = EmbyDataUpdateCoordinator.get_image_url(coord, "item-1")
        assert set(parse_qs(urlsplit(url).query)) == {SIGN_QUERY_PARAM}
