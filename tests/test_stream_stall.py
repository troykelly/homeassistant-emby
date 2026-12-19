"""Regression tests for proxy timeout and response commitment (#582)."""

from __future__ import annotations

import asyncio
from http import HTTPStatus
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from homeassistant.components.http.auth import STORAGE_KEY
from homeassistant.components.http.const import KEY_HASS_REFRESH_TOKEN_ID
from homeassistant.helpers.http import KEY_HASS

from custom_components.embymedia import stream_proxy
from custom_components.embymedia.stream_proxy import EmbyStreamProxyView

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from homeassistant.core import HomeAssistant

SERVER_ID = "server-123"


def _request(hass: HomeAssistant) -> web.Request:
    """Build a mock client request with a real response writer interface."""
    app = web.Application()
    app[KEY_HASS] = hass
    request = make_mocked_request("GET", "/", app=app)
    hass.data[STORAGE_KEY] = "content-refresh-token-id"
    request[KEY_HASS_REFRESH_TOKEN_ID] = hass.data[STORAGE_KEY]
    return request


def _view() -> EmbyStreamProxyView:
    """Return a proxy view bound to a mock coordinator."""
    coordinator = MagicMock()
    coordinator.client.base_url = "http://emby.local:8096"
    coordinator.client.api_key = "test-key"
    view = EmbyStreamProxyView()
    view._find_coordinator = MagicMock(return_value=coordinator)  # type: ignore[method-assign]
    return view


def _body_raising(exc: BaseException | None) -> MagicMock:
    """Return a mock upstream response that can fail after one chunk."""
    response = MagicMock()
    response.status = HTTPStatus.PARTIAL_CONTENT
    response.headers = {"Content-Type": "video/mp4", "Content-Range": "bytes 0-3/8"}

    async def iter_chunked(chunk_size: int) -> AsyncIterator[bytes]:
        yield b"ab"
        if exc is not None:
            raise exc
        yield b"cd"

    response.content.iter_chunked = iter_chunked
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=response)
    context.__aexit__ = AsyncMock(return_value=None)
    session = MagicMock()
    session.get = MagicMock(return_value=context)
    return session


async def test_request_bounds_pool_wait_without_total_timeout(hass: HomeAssistant) -> None:
    """Pool acquisition is bounded while progressing streams have no total deadline."""
    session = _body_raising(None)
    with patch.object(stream_proxy, "async_get_clientsession", return_value=session):
        result = await _view().get(_request(hass), SERVER_ID, "video", "item-1")
    assert result.status == HTTPStatus.PARTIAL_CONTENT
    timeout = session.get.call_args.kwargs["timeout"]
    assert isinstance(timeout, aiohttp.ClientTimeout)
    assert timeout.total is None
    assert timeout.connect == stream_proxy.STREAM_CONNECT_TIMEOUT
    assert timeout.sock_connect == stream_proxy.STREAM_CONNECT_TIMEOUT
    assert timeout.sock_read == stream_proxy.STREAM_READ_IDLE_TIMEOUT


@pytest.mark.usefixtures("socket_enabled")
async def test_saturated_pool_times_out_and_recovers(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real connector times out in the queue and can serve the next request."""
    release = asyncio.Event()
    calls = 0

    async def upstream(request: web.Request) -> web.StreamResponse:
        nonlocal calls
        calls += 1
        response = web.StreamResponse(headers={"Content-Length": "3"})
        await response.prepare(request)
        await response.write(b"a")
        await release.wait()
        await response.write(b"bc")
        return response

    app = web.Application()
    app.router.add_get("/{path:.*}", upstream)
    monkeypatch.setattr(stream_proxy, "STREAM_CONNECT_TIMEOUT", 0.1)
    # Keep the only slot acquired while the view queues its own request.
    async with (
        TestServer(app) as server,
        aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=1)) as session,
        session.get(server.make_url("/held")) as held,
    ):
        view = _view()
        view._find_coordinator.return_value.client.base_url = str(server.make_url("/")).rstrip("/")
        with patch.object(stream_proxy, "async_get_clientsession", return_value=session):
            try:
                async with asyncio.timeout(2):
                    assert await held.content.readexactly(1) == b"a"
                    result = await view.get(_request(hass), SERVER_ID, "video", "item-1")
                assert result.status == HTTPStatus.GATEWAY_TIMEOUT
                assert calls == 1
            finally:
                release.set()
            assert await held.read() == b"bc"
            result = await view.get(_request(hass), SERVER_ID, "video", "item-1")
            assert result.status == HTTPStatus.OK
            assert calls == 2


@pytest.mark.usefixtures("socket_enabled")
async def test_committed_chunked_failure_is_incomplete_on_the_wire(hass: HomeAssistant) -> None:
    """An aiohttp client must not see a successful chunked EOF or replacement response."""
    session = _body_raising(None)
    upstream = session.get.return_value.__aenter__.return_value
    release = asyncio.Event()

    async def chunks(chunk_size: int) -> AsyncIterator[bytes]:
        yield b"ab"
        await release.wait()
        raise aiohttp.SocketTimeoutError

    upstream.content.iter_chunked = chunks
    app = web.Application()
    app[KEY_HASS] = hass
    view = _view()

    async def fetch(request: web.Request) -> web.StreamResponse:
        request[KEY_HASS_REFRESH_TOKEN_ID] = hass.data[STORAGE_KEY]
        return await view.get(request, SERVER_ID, "video", "item-1")

    hass.data[STORAGE_KEY] = "content-refresh-token-id"
    app.router.add_get("/", fetch)
    with patch.object(stream_proxy, "async_get_clientsession", return_value=session):
        async with TestClient(TestServer(app)) as client, asyncio.timeout(2):
            try:
                async with client.get("/") as result:
                    assert result.status == HTTPStatus.PARTIAL_CONTENT
                    assert result.headers["Transfer-Encoding"] == "chunked"
                    assert await result.content.readexactly(2) == b"ab"
                    release.set()
                    with pytest.raises(aiohttp.ClientPayloadError):
                        await result.read()
            finally:
                release.set()
    session.get.return_value.__aexit__.assert_awaited_once()


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (aiohttp.ConnectionTimeoutError(), HTTPStatus.GATEWAY_TIMEOUT),
        (aiohttp.SocketTimeoutError(), HTTPStatus.GATEWAY_TIMEOUT),
        (TimeoutError(), HTTPStatus.GATEWAY_TIMEOUT),
        (aiohttp.ClientError(), HTTPStatus.BAD_GATEWAY),
        (OSError(), HTTPStatus.BAD_GATEWAY),
    ],
)
async def test_failure_before_headers(
    hass: HomeAssistant, error: Exception, status: HTTPStatus
) -> None:
    """Distinguish all timeout classes from non-timeout upstream errors."""
    session = MagicMock()
    session.get.return_value.__aenter__.side_effect = error
    request = _request(hass)
    with patch.object(stream_proxy, "async_get_clientsession", return_value=session):
        result = await _view().get(request, SERVER_ID, "video", "item-1")
    assert result.status == status
    request.writer.write_headers.assert_not_called()
    request.transport.abort.assert_not_called()


@pytest.mark.parametrize(
    "error", [aiohttp.SocketTimeoutError(), TimeoutError(), aiohttp.ClientError(), OSError()]
)
async def test_failure_after_headers(hass: HomeAssistant, error: Exception) -> None:
    """Keep the original response, abort the transport and release the upstream."""
    session = _body_raising(error)
    request = _request(hass)
    with patch.object(stream_proxy, "async_get_clientsession", return_value=session):
        result = await _view().get(request, SERVER_ID, "video", "item-1")
    assert result.status == HTTPStatus.PARTIAL_CONTENT
    assert result.headers["Content-Range"] == "bytes 0-3/8"
    assert not result.keep_alive
    request.transport.abort.assert_called_once()
    request.writer.write.assert_called_once_with(b"ab")
    request.writer.write_eof.assert_not_called()
    session.get.return_value.__aexit__.assert_awaited_once()


async def test_cancellation_after_headers(hass: HomeAssistant) -> None:
    """Cancellation propagates and releases both sides, without a normal EOF."""
    session = _body_raising(asyncio.CancelledError())
    request = _request(hass)
    with (
        patch.object(stream_proxy, "async_get_clientsession", return_value=session),
        pytest.raises(asyncio.CancelledError),
    ):
        await _view().get(request, SERVER_ID, "video", "item-1")
    request.transport.abort.assert_called_once()
    session.get.return_value.__aexit__.assert_awaited_once()
    request.writer.write_eof.assert_not_called()


async def test_peer_gone_after_headers(hass: HomeAssistant) -> None:
    """Keep the original response when the downstream transport is already gone."""
    session = _body_raising(ConnectionResetError())
    request = _request(hass)
    request.protocol.transport = None
    with patch.object(stream_proxy, "async_get_clientsession", return_value=session):
        result = await _view().get(request, SERVER_ID, "video", "item-1")
    assert result.status == HTTPStatus.PARTIAL_CONTENT
    assert not result.keep_alive
    request.writer.write_eof.assert_not_called()
    session.get.return_value.__aexit__.assert_awaited_once()


async def test_cancellation_before_headers(hass: HomeAssistant) -> None:
    """A cancellation before the response starts must not produce an error response."""
    session = MagicMock()
    session.get.return_value.__aenter__.side_effect = asyncio.CancelledError()
    request = _request(hass)
    with (
        patch.object(stream_proxy, "async_get_clientsession", return_value=session),
        pytest.raises(asyncio.CancelledError),
    ):
        await _view().get(request, SERVER_ID, "video", "item-1")
    request.transport.abort.assert_not_called()
