"""Stream timeout behaviour (#342 B1 / B2).

No real socket is opened (the suite blocks sockets). These tests therefore
prove two things and nothing more:

1. The timeout configuration handed to aiohttp is idle-only
   (``total`` is None, ``sock_connect`` and ``sock_read`` are set).
2. A timeout raised while reading the upstream body maps to the proxy's
   error response: ``SocketTimeoutError`` (an aiohttp ``ClientError``) gives
   502, and a plain ``TimeoutError`` gives 504.

They do NOT prove that a real stalled upstream is released; that behaviour
is aiohttp's own and is not exercised here.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from aiohttp import web
from homeassistant.components.http.auth import STORAGE_KEY
from homeassistant.components.http.const import KEY_HASS_REFRESH_TOKEN_ID
from homeassistant.helpers.http import KEY_HASS

from custom_components.embymedia import stream_proxy
from custom_components.embymedia.stream_proxy import EmbyStreamProxyView

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from homeassistant.core import HomeAssistant

SERVER_ID = "server-123"


def _request(hass: HomeAssistant) -> MagicMock:
    """Build a mock client request with no query and no Range header."""
    request = MagicMock(spec=web.Request)
    request.app = {KEY_HASS: hass}
    hass.data[STORAGE_KEY] = "content-refresh-token-id"
    request.get = {KEY_HASS_REFRESH_TOKEN_ID: hass.data[STORAGE_KEY]}.get
    request.query = {}
    request.headers = {}
    return request


def _view() -> EmbyStreamProxyView:
    """Return a proxy view bound to a mock coordinator."""
    coordinator = MagicMock()
    coordinator.client.base_url = "http://emby.local:8096"
    coordinator.client.api_key = "super-secret-key"
    view = EmbyStreamProxyView()
    view._find_coordinator = MagicMock(return_value=coordinator)  # type: ignore[method-assign]
    return view


def _body_raising(exc: BaseException) -> MagicMock:
    """Upstream response whose body iterator raises ``exc`` on the first read."""
    response = MagicMock()
    response.status = HTTPStatus.OK
    response.headers = {"Content-Type": "video/mp4"}

    async def iter_chunked(chunk_size: int) -> AsyncIterator[bytes]:
        del chunk_size
        yield b""  # pragma: no cover - never reached; keeps this an async generator
        raise exc

    response.content = MagicMock()
    response.content.iter_chunked = iter_chunked
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=response)
    context.__aexit__ = AsyncMock(return_value=None)
    session = MagicMock()
    session.get = MagicMock(return_value=context)
    return session


class TestStreamTimeoutConfig:
    """The timeout handed to aiohttp is idle-only (config assertion, not a stall test)."""

    async def test_request_uses_idle_only_timeouts(self, hass: HomeAssistant) -> None:
        """total is None; sock_connect and sock_read are set."""
        session = _body_raising(aiohttp.ServerTimeoutError("idle"))
        with (
            patch(
                "custom_components.embymedia.stream_proxy.async_get_clientsession",
                return_value=session,
            ),
            patch.object(web.StreamResponse, "prepare", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write", new_callable=AsyncMock),
        ):
            await _view().get(_request(hass), SERVER_ID, "video", "item-1")

        _, kwargs = session.get.call_args
        timeout = kwargs["timeout"]
        assert isinstance(timeout, aiohttp.ClientTimeout)
        assert timeout.total is None
        assert timeout.sock_connect == stream_proxy.STREAM_CONNECT_TIMEOUT
        assert timeout.sock_read == stream_proxy.STREAM_READ_IDLE_TIMEOUT
        assert timeout.sock_read is not None


class TestStreamTimeoutErrorMapping:
    """Timeout errors raised while reading the body map to the proxy's error response."""

    async def test_socket_read_timeout_maps_to_502(self, hass: HomeAssistant) -> None:
        """aiohttp's SocketTimeoutError is a ClientError, so it hits the 502 branch.

        Documented choice: a mid-body stall surfaces as 502 (not 504), because
        SocketTimeoutError subclasses ClientError and the ClientError handler
        runs before the TimeoutError handler.
        """
        session = _body_raising(aiohttp.SocketTimeoutError("read timed out"))
        with (
            patch(
                "custom_components.embymedia.stream_proxy.async_get_clientsession",
                return_value=session,
            ),
            patch.object(web.StreamResponse, "prepare", new_callable=AsyncMock),
            patch.object(web.StreamResponse, "write", new_callable=AsyncMock),
        ):
            result = await _view().get(_request(hass), SERVER_ID, "video", "item-1")
        assert result.status == HTTPStatus.BAD_GATEWAY

    async def test_plain_timeout_maps_to_504_before_body(self, hass: HomeAssistant) -> None:
        """A bare TimeoutError from the upstream request returns 504."""
        session = MagicMock()
        session.get = MagicMock(side_effect=TimeoutError())
        with patch(
            "custom_components.embymedia.stream_proxy.async_get_clientsession",
            return_value=session,
        ):
            result = await _view().get(_request(hass), SERVER_ID, "video", "item-1")
        assert result.status == HTTPStatus.GATEWAY_TIMEOUT
