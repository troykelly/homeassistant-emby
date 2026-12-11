"""WebSocket ownership: one live socket, one reader, honest uptime (#523 review).

The fakes follow aiohttp: ``close()`` sets ``closed`` and ends iteration.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator
from custom_components.embymedia.metrics import MetricsCollector
from custom_components.embymedia.websocket import MAX_JSON_DECODE_ERRORS, EmbyWebSocket


class _Socket:
    """A socket that delivers queued frames and then waits until closed."""

    def __init__(self, frames: list[MagicMock] | None = None) -> None:
        self.closed = False
        self.close_calls = 0
        self.send_str = AsyncMock()
        self._frames = list(frames or [])
        self._ended = asyncio.Event()

    async def close(self) -> None:
        self.close_calls += 1
        self.drop()

    def drop(self) -> None:
        self.closed = True
        self._ended.set()

    def __aiter__(self) -> _Socket:
        return self

    async def __anext__(self) -> MagicMock:
        if self._frames:
            return self._frames.pop(0)
        await self._ended.wait()
        raise StopAsyncIteration


def _bad() -> MagicMock:
    return MagicMock(type=aiohttp.WSMsgType.TEXT, data="{not json")


def _websocket(session: MagicMock, metrics: MetricsCollector) -> EmbyWebSocket:
    return EmbyWebSocket(
        host="emby.local",
        port=8096,
        api_key="test-key",
        ssl=False,
        device_id="test-device",
        session=session,
        metrics=metrics,
    )


class TestSingleLiveSocket:
    """async_connect never orphans a live socket."""

    async def test_connect_while_connected_keeps_the_live_socket(self) -> None:
        metrics = MetricsCollector()
        old, new = _Socket(), _Socket()
        session = MagicMock()
        session.ws_connect = AsyncMock(side_effect=[old, new])
        ws = _websocket(session, metrics)

        await ws.async_connect()
        metrics.get_websocket_stats().connected_since = 1.0
        await ws.async_start_reconnect_loop()

        assert session.ws_connect.await_count == 1
        assert ws._ws is old
        assert not old.closed
        assert metrics.get_websocket_stats().connected_since == 1.0

    async def test_concurrent_connects_open_one_socket(self) -> None:
        gate = asyncio.Event()
        sockets: list[_Socket] = []

        async def connect(*args: object, **kwargs: object) -> _Socket:
            await gate.wait()
            sockets.append(_Socket())
            return sockets[-1]

        session = MagicMock()
        session.ws_connect = connect
        ws = _websocket(session, MetricsCollector())

        tasks = [asyncio.create_task(ws.async_connect()) for _ in range(2)]
        await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(*tasks)

        assert len(sockets) == 1

    async def test_disconnect_during_handshake_closes_the_late_socket(self) -> None:
        metrics = MetricsCollector()
        gate = asyncio.Event()
        late = _Socket()

        async def connect(*args: object, **kwargs: object) -> _Socket:
            await gate.wait()
            return late

        session = MagicMock()
        session.ws_connect = connect
        ws = _websocket(session, metrics)
        callback = MagicMock()
        ws.set_connection_callback(callback)

        task = asyncio.create_task(ws.async_connect())
        await asyncio.sleep(0)
        await ws.async_disconnect()
        gate.set()
        await task

        assert late.closed
        assert not ws.connected
        assert metrics.get_websocket_stats().connected_since is None
        assert callback.call_args_list[-1].args == (False,)

    async def test_slow_disconnect_does_not_drop_a_newer_connection(self) -> None:
        metrics = MetricsCollector()
        release = asyncio.Event()

        class _SlowClose(_Socket):
            async def close(self) -> None:
                self.drop()
                await release.wait()

        new = _Socket()
        session = MagicMock()
        session.ws_connect = AsyncMock(side_effect=[_SlowClose(), new])
        ws = _websocket(session, metrics)
        callback = MagicMock()
        ws.set_connection_callback(callback)

        await ws.async_connect()
        disconnect = asyncio.create_task(ws.async_disconnect())
        await asyncio.sleep(0)
        await ws.async_connect()
        release.set()
        await disconnect

        assert ws._ws is new
        assert metrics.get_websocket_stats().connected_since is not None
        assert callback.call_args_list[-1].args == (True,)


class TestIntentionalReaderBreakClosesSocket:
    """A reader that stops on purpose closes its socket before ending uptime."""

    async def test_too_many_bad_frames_closes_the_socket(self) -> None:
        metrics = MetricsCollector()
        sock = _Socket([_bad() for _ in range(MAX_JSON_DECODE_ERRORS)])
        session = MagicMock()
        session.ws_connect = AsyncMock(return_value=sock)
        ws = _websocket(session, metrics)

        await ws.async_connect()
        await ws.async_run_receive_loop()

        assert sock.close_calls == 1
        assert not ws.connected
        assert metrics.get_websocket_stats().connected_since is None

    async def test_uptime_kept_when_close_does_not_close(self) -> None:
        metrics = MetricsCollector()
        sock = _Socket([_bad() for _ in range(MAX_JSON_DECODE_ERRORS)])
        sock.close = AsyncMock(side_effect=OSError("close failed"))  # type: ignore[method-assign]
        session = MagicMock()
        session.ws_connect = AsyncMock(return_value=sock)
        ws = _websocket(session, metrics)

        await ws.async_connect()
        await ws.async_run_receive_loop()

        assert ws.connected
        assert metrics.get_websocket_stats().connected_since is not None

    async def test_cancel_during_close_still_ends_uptime_of_closed_socket(self) -> None:
        metrics = MetricsCollector()

        class _NoReply(_Socket):
            async def close(self) -> None:
                self.drop()
                await asyncio.Event().wait()  # The peer never answers.

        session = MagicMock()
        session.ws_connect = AsyncMock(
            return_value=_NoReply([_bad() for _ in range(MAX_JSON_DECODE_ERRORS)])
        )
        ws = _websocket(session, metrics)

        await ws.async_connect()
        reader = asyncio.create_task(ws.async_run_receive_loop())
        await _spin()
        reader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reader

        assert metrics.get_websocket_stats().connected_since is None

    async def test_new_connection_gets_a_fresh_bad_frame_budget(self) -> None:
        first = _Socket([_bad() for _ in range(MAX_JSON_DECODE_ERRORS)])
        second = _Socket([_bad()])
        session = MagicMock()
        session.ws_connect = AsyncMock(side_effect=[first, second])
        ws = _websocket(session, MetricsCollector())

        await ws.async_connect()
        await ws.async_run_receive_loop()
        await ws.async_connect()
        reader = asyncio.create_task(ws.async_run_receive_loop())
        for _ in range(5):
            await asyncio.sleep(0)

        assert not reader.done()
        assert not second.closed
        second.drop()
        await reader

    async def test_real_server_sees_the_close_after_bad_frames(self, socket_enabled: None) -> None:
        server_saw_close = asyncio.Event()

        async def handler(request: web.Request) -> web.WebSocketResponse:
            response = web.WebSocketResponse()
            await response.prepare(request)
            for _ in range(MAX_JSON_DECODE_ERRORS):
                await response.send_str("{not json")
            async for _msg in response:
                pass
            server_saw_close.set()
            return response

        app = web.Application()
        app.router.add_get("/embywebsocket", handler)
        metrics = MetricsCollector()
        async with TestServer(app, host="127.0.0.1") as server, aiohttp.ClientSession() as session:
            assert server.port is not None
            ws = EmbyWebSocket(
                host="127.0.0.1",
                port=server.port,
                api_key="test-key",
                ssl=False,
                device_id="test-device",
                session=session,
                metrics=metrics,
            )
            await ws.async_connect()
            client_socket = ws._ws
            assert client_socket is not None
            try:
                async with asyncio.timeout(5):
                    await ws.async_run_receive_loop()
                    await server_saw_close.wait()
                assert not ws.connected
                assert metrics.get_websocket_stats().connected_since is None
            finally:
                await ws.async_disconnect()
                # aiohttp 3.14 can re-arm its heartbeat timer when data arrives
                # during close(); a closed socket never cancels it again.
                client_socket._cancel_heartbeat()


def _coordinator(
    hass: HomeAssistant, entry: MockConfigEntry
) -> tuple[EmbyDataUpdateCoordinator, MetricsCollector]:
    entry.add_to_hass(hass)
    client = MagicMock()
    client.metrics = MetricsCollector()
    client.host = "emby.local"
    client.port = 8096
    client.api_key = "test-key"
    client.ssl = False
    client.async_get_server_info = AsyncMock()
    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=client,
        server_id="server-123",
        server_name="Test Server",
        config_entry=entry,
    )
    return coordinator, client.metrics


async def _spin() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


class TestCoordinatorRecovery:
    """Recovery leaves exactly one live socket with a running reader."""

    async def test_recovery_leaves_a_healthy_stream_alone(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        coordinator, _ = _coordinator(hass, mock_config_entry)
        old, new = _Socket(), _Socket()
        session = MagicMock()
        session.ws_connect = AsyncMock(side_effect=[old, new])
        await coordinator.async_setup_websocket(session)
        reader = coordinator._websocket_receive_task

        await coordinator._attempt_recovery()

        assert session.ws_connect.await_count == 1
        assert coordinator._websocket_receive_task is reader
        assert reader is not None and not reader.done()
        assert not old.closed
        await coordinator.async_shutdown_websocket()

    async def test_recovery_after_drop_subscribes_and_starts_a_reader(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        coordinator, metrics = _coordinator(hass, mock_config_entry)
        old, new = _Socket(), _Socket()
        session = MagicMock()
        session.ws_connect = AsyncMock(side_effect=[old, new])
        await coordinator.async_setup_websocket(session)
        old.drop()
        await _spin()

        await coordinator._attempt_recovery()
        await _spin()

        reader = coordinator._websocket_receive_task
        assert reader is not None and not reader.done()
        new.send_str.assert_awaited_once()
        assert metrics.get_websocket_stats().connected_since is not None
        await coordinator.async_shutdown_websocket()
        assert new.closed
        assert reader.done()

    async def test_recovery_replaces_a_live_socket_that_has_no_reader(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        coordinator, _ = _coordinator(hass, mock_config_entry)
        old, new = _Socket(), _Socket()
        old.send_str.side_effect = aiohttp.ClientConnectionError("send failed")
        session = MagicMock()
        session.ws_connect = AsyncMock(side_effect=[old, new])
        await coordinator.async_setup_websocket(session)

        await coordinator._attempt_recovery()
        await _spin()

        assert old.closed
        reader = coordinator._websocket_receive_task
        assert reader is not None and not reader.done()
        await coordinator.async_shutdown_websocket()

    async def test_concurrent_recoveries_open_one_stream(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        coordinator, _ = _coordinator(hass, mock_config_entry)
        old, new, extra = _Socket(), _Socket(), _Socket()
        gate = asyncio.Event()

        async def blocked_send(message: str) -> None:
            await gate.wait()

        new.send_str.side_effect = blocked_send
        session = MagicMock()
        session.ws_connect = AsyncMock(side_effect=[old, new, extra])
        await coordinator.async_setup_websocket(session)
        old.drop()
        await _spin()

        first = asyncio.create_task(coordinator._attempt_recovery())
        await _spin()
        await coordinator._attempt_recovery()
        gate.set()
        await first

        assert session.ws_connect.await_count == 2
        assert not new.closed
        assert coordinator._websocket_receive_task is not None
        await coordinator.async_shutdown_websocket()

    async def test_recovery_closes_the_socket_when_subscribe_fails(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        coordinator, metrics = _coordinator(hass, mock_config_entry)
        old, new = _Socket(), _Socket()
        new.send_str.side_effect = aiohttp.ClientConnectionError("send failed")
        session = MagicMock()
        session.ws_connect = AsyncMock(side_effect=[old, new])
        await coordinator.async_setup_websocket(session)
        old.drop()
        await _spin()

        await coordinator._attempt_recovery()

        assert new.closed
        assert coordinator._websocket_receive_task is None
        assert metrics.get_websocket_stats().connected_since is None
        await coordinator.async_shutdown_websocket()

    @pytest.mark.parametrize("stage", ["handshake", "subscribe"])
    async def test_shutdown_during_recovery_leaves_nothing_open(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry, stage: str
    ) -> None:
        coordinator, _ = _coordinator(hass, mock_config_entry)
        old, new = _Socket(), _Socket()
        gate = asyncio.Event()

        async def blocked_send(message: str) -> None:
            await gate.wait()

        async def connect(*args: object, **kwargs: object) -> _Socket:
            if old.closed:
                if stage == "handshake":
                    await gate.wait()
                return new
            return old

        if stage == "subscribe":
            new.send_str.side_effect = blocked_send
        session = MagicMock()
        session.ws_connect = connect
        await coordinator.async_setup_websocket(session)
        old.drop()
        await _spin()

        recovery = asyncio.create_task(coordinator._attempt_recovery())
        await _spin()
        await coordinator.async_shutdown_websocket()
        gate.set()
        await recovery

        assert new.closed
        assert coordinator._websocket_receive_task is None

    async def test_shutdown_while_recovery_closes_a_stale_socket_does_not_reconnect(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry
    ) -> None:
        coordinator, _ = _coordinator(hass, mock_config_entry)
        release = asyncio.Event()

        class _SlowClose(_Socket):
            async def close(self) -> None:
                await release.wait()
                self.drop()

        old, new = _SlowClose(), _Socket()
        old.send_str.side_effect = None
        session = MagicMock()
        session.ws_connect = AsyncMock(side_effect=[old, new])
        await coordinator.async_setup_websocket(session)
        # A live socket whose reader has gone.
        reader = coordinator._websocket_receive_task
        assert reader is not None
        reader.cancel()
        await _spin()

        recovery = asyncio.create_task(coordinator._attempt_recovery())
        await _spin()
        shutdown = asyncio.create_task(coordinator.async_shutdown_websocket())
        await _spin()
        release.set()
        await asyncio.gather(recovery, shutdown)

        assert session.ws_connect.await_count == 1

    @pytest.mark.parametrize("stage", ["handshake", "subscribe"])
    async def test_shutdown_during_initial_setup_leaves_nothing_open(
        self, hass: HomeAssistant, mock_config_entry: MockConfigEntry, stage: str
    ) -> None:
        coordinator, metrics = _coordinator(hass, mock_config_entry)
        late = _Socket()
        gate = asyncio.Event()

        async def blocked_send(message: str) -> None:
            await gate.wait()

        async def connect(*args: object, **kwargs: object) -> _Socket:
            if stage == "handshake":
                await gate.wait()
            return late

        if stage == "subscribe":
            late.send_str.side_effect = blocked_send
        session = MagicMock()
        session.ws_connect = connect

        setup = asyncio.create_task(coordinator.async_setup_websocket(session))
        await _spin()
        await coordinator.async_shutdown_websocket()
        gate.set()
        await setup

        assert late.closed
        assert coordinator._websocket is None
        assert coordinator._websocket_receive_task is None
        assert metrics.get_websocket_stats().connected_since is None
