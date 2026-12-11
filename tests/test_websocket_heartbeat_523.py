"""No heartbeat timer outlives a closed socket (#523 review).

aiohttp 3.14 re-arms the heartbeat when data arrives, including the peer's close
reply that ``close()`` reads after it has already cancelled the heartbeat. These
tests run a real client and server and look for the timer on the event loop.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components.embymedia.websocket import MAX_JSON_DECODE_ERRORS, EmbyWebSocket

Handler = Callable[[web.WebSocketResponse], Awaitable[None]]


def _live_heartbeats() -> list[asyncio.TimerHandle]:
    """Return the scheduled, uncancelled client heartbeat timers."""
    # asyncio has no public view of its timers.
    scheduled: list[asyncio.TimerHandle] = vars(asyncio.get_running_loop())["_scheduled"]
    return [
        handle
        for handle in scheduled
        if not handle.cancelled() and "ClientWebSocketResponse._send_heartbeat" in repr(handle)
    ]


async def _spin() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


async def _drain(response: web.WebSocketResponse) -> None:
    async for _msg in response:
        pass


@asynccontextmanager
async def _client(serve: Handler = _drain) -> AsyncIterator[EmbyWebSocket]:
    async def handler(request: web.Request) -> web.WebSocketResponse:
        response = web.WebSocketResponse()
        await response.prepare(request)
        await serve(response)
        return response

    app = web.Application()
    app.router.add_get("/embywebsocket", handler)
    async with TestServer(app, host="127.0.0.1") as server, aiohttp.ClientSession() as session:
        assert server.port is not None
        ws = EmbyWebSocket(
            host="127.0.0.1",
            port=server.port,
            api_key="test-key",
            ssl=False,
            device_id="test-device",
            session=session,
        )
        try:
            async with asyncio.timeout(5):
                yield ws
        finally:
            # Keep a failing test from also tripping the lingering-timer check.
            for handle in _live_heartbeats():
                handle.cancel()


@pytest.mark.usefixtures("socket_enabled")
class TestNoHeartbeatAfterClose:
    """Every production close path leaves no heartbeat timer behind."""

    async def test_open_socket_has_a_heartbeat(self) -> None:
        async with _client() as ws:
            await ws.async_connect()
            assert len(_live_heartbeats()) == 1
            await ws.async_disconnect()

    @pytest.mark.parametrize("with_reader", [False, True])
    async def test_disconnect(self, with_reader: bool) -> None:
        async with _client() as ws:
            await ws.async_connect()
            reader = asyncio.create_task(ws.async_run_receive_loop()) if with_reader else None
            await _spin()

            await ws.async_disconnect()
            if reader is not None:
                await reader
            await _spin()

            assert _live_heartbeats() == []

    async def test_shutdown_cancels_the_reader_then_stops(self) -> None:
        """The coordinator's unload order."""
        async with _client() as ws:
            await ws.async_connect()
            reader = asyncio.create_task(ws.async_run_receive_loop())
            await _spin()

            reader.cancel()
            with pytest.raises(asyncio.CancelledError):
                await reader
            await ws.async_stop_reconnect_loop()
            await _spin()

            assert _live_heartbeats() == []

    async def test_reader_cancelled_inside_aiohttps_own_close(self) -> None:
        """aiohttp closes from within the reader; cancelling it skips our close."""
        async with _client() as ws:
            await ws.async_connect()
            socket = ws._ws
            assert socket is not None

            async def closed_then_held() -> aiohttp.WSMessage:
                await socket.close()  # Leaves the re-armed timer on 3.14.
                await asyncio.Event().wait()
                raise AssertionError("unreachable")

            socket.receive = closed_then_held  # type: ignore[method-assign]
            reader = asyncio.create_task(ws.async_run_receive_loop())
            await asyncio.sleep(0.05)
            reader.cancel()
            with pytest.raises(asyncio.CancelledError):
                await reader
            await _spin()

            assert _live_heartbeats() == []

    async def test_reader_abandons_the_connection(self) -> None:
        async def serve(response: web.WebSocketResponse) -> None:
            for _ in range(MAX_JSON_DECODE_ERRORS):
                await response.send_str("{not json")
            await _drain(response)

        async with _client(serve) as ws:
            await ws.async_connect()
            await ws.async_run_receive_loop()
            await _spin()

            assert not ws.connected
            assert _live_heartbeats() == []

    async def test_server_closes_the_connection(self) -> None:
        async def serve(response: web.WebSocketResponse) -> None:
            await response.close()

        async with _client(serve) as ws:
            await ws.async_connect()
            await ws.async_run_receive_loop()
            await _spin()

            assert _live_heartbeats() == []

    async def test_late_handshake(self) -> None:
        async with _client() as ws:
            connect = ws._session.ws_connect
            opened: asyncio.Future[aiohttp.ClientWebSocketResponse] = asyncio.Future()
            release = asyncio.Event()

            async def held_connect(url: str, **kwargs: int) -> aiohttp.ClientWebSocketResponse:
                socket = await connect(url, **kwargs)
                opened.set_result(socket)
                await release.wait()
                return socket

            ws._session.ws_connect = held_connect  # type: ignore[assignment,method-assign]
            task = asyncio.create_task(ws.async_connect())
            socket = await opened
            await ws.async_disconnect()
            release.set()
            await task
            await _spin()

            assert socket.closed
            assert _live_heartbeats() == []

    async def test_disconnect_cancelled_while_awaiting_the_close_reply(self) -> None:
        send_data = asyncio.Event()
        finish = asyncio.Event()

        async def serve(response: web.WebSocketResponse) -> None:
            # Never read, so the client's close frame is never answered.
            await send_data.wait()
            await response.send_str("{}")
            await finish.wait()

        async with _client(serve) as ws:
            await ws.async_connect()
            disconnect = asyncio.create_task(ws.async_disconnect())
            await _spin()
            send_data.set()
            await asyncio.sleep(0.05)

            disconnect.cancel()
            with pytest.raises(asyncio.CancelledError):
                await disconnect
            await _spin()
            finish.set()

            assert _live_heartbeats() == []
