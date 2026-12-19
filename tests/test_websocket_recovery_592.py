"""Exercise subscription recovery and valid-push freshness (#592)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from homeassistant.util import dt as dt_util

from custom_components.embymedia.const import CONF_WEBSOCKET_INTERVAL, DOMAIN
from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator
from custom_components.embymedia.exceptions import EmbyConnectionError
from tests.ha_test_support import MockConfigEntry

if TYPE_CHECKING:
    from collections.abc import Callable

    from homeassistant.core import HomeAssistant


def _coordinator(hass: HomeAssistant) -> EmbyDataUpdateCoordinator:
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={CONF_WEBSOCKET_INTERVAL: 500})
    entry.add_to_hass(hass)
    client = MagicMock(host="127.0.0.1", port=1234, ssl=False, api_key="test-key")
    client.async_ping = AsyncMock(return_value=True)
    client.async_get_server_info = AsyncMock(return_value={})
    client.async_get_sessions = AsyncMock(return_value=[])
    return EmbyDataUpdateCoordinator(hass, client, "server-592", "Emby", entry, scan_interval=10)


def _session(device: str) -> dict[str, object]:
    return {
        "Id": device,
        "DeviceId": device,
        "Client": "Emby Theater",
        "DeviceName": device,
        "SupportsRemoteControl": True,
    }


async def _until(predicate: Callable[[], bool]) -> None:
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.01)


@pytest.mark.usefixtures("socket_enabled")
async def test_reconnect_resubscribes_after_eof(hass: HomeAssistant) -> None:
    """Restore listener after EOF even when REST is healthy and first retry fails."""
    coordinator = _coordinator(hass)
    subscriptions: list[object] = []
    release_first = asyncio.Event()
    release_second = asyncio.Event()
    attempts = 0

    async def socket(request: web.Request) -> web.StreamResponse:
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            return web.Response(status=503)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        subscriptions.append(await ws.receive_json())
        if attempts == 1:
            for _ in range(coordinator.WEBSOCKET_STABLE_THRESHOLD):
                await ws.send_json({"MessageType": "Sessions", "Data": [_session("old")]})
            await release_first.wait()
        else:
            await ws.send_json({"MessageType": [], "Data": []})
            await ws.send_json({"MessageType": "Sessions", "Data": [_session("new")]})
            await release_second.wait()
        await ws.close()
        return ws

    app = web.Application()
    app.router.add_get("/embywebsocket", socket)
    with patch("custom_components.embymedia.coordinator.DEFAULT_RECONNECT_INTERVAL", 0.05):
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            coordinator.client.port = server.port
            try:
                await coordinator.async_setup_websocket(session)
                await _until(lambda: coordinator.polling_disabled)
                assert coordinator.get_session("old") is not None
                release_first.set()
                await _until(lambda: not coordinator.websocket_enabled)
                assert not coordinator.polling_disabled
                assert not coordinator._push_is_healthy()
                await coordinator.async_refresh()
                await _until(lambda: coordinator.get_session("new") is not None)
                assert coordinator.websocket_enabled
                assert coordinator._push_is_healthy()
                assert not coordinator.polling_disabled
                assert attempts == 3
                assert subscriptions == [{"MessageType": "SessionsStart", "Data": "0,500"}] * 2
                release_second.set()
                await _until(lambda: not coordinator.websocket_enabled)
            finally:
                release_first.set()
                release_second.set()
                await coordinator.async_shutdown_websocket()
                await coordinator.async_shutdown()
            assert coordinator.websocket is None
            assert coordinator._websocket_receive_task is None
            assert not coordinator.websocket_enabled
            await asyncio.sleep(0.2)
            assert attempts == 3


async def test_invalid_pushes_do_not_count_or_refresh_age(hass: HomeAssistant) -> None:
    """Only accepted snapshots count, including valid empty snapshots."""
    coordinator = _coordinator(hass)
    coordinator._handle_websocket_connection(True)
    try:
        for _ in range(coordinator.WEBSOCKET_STABLE_THRESHOLD):
            coordinator._handle_websocket_message("Unrelated", {})
            coordinator._handle_websocket_message("Sessions", {})
            coordinator._handle_websocket_message("Sessions", [{"Id": "bad"}])
        assert not coordinator.polling_disabled
        assert not coordinator._push_is_healthy()
        coordinator._handle_websocket_message("Sessions", [None])
        for _ in range(coordinator.WEBSOCKET_STABLE_THRESHOLD):
            coordinator._handle_websocket_message("Sessions", [])
        assert coordinator.polling_disabled
        stamp = coordinator._last_sessions_push
        coordinator._handle_websocket_message("Sessions", [{"Id": "bad"}])
        assert coordinator._last_sessions_push == stamp
        assert not coordinator.polling_disabled
    finally:
        await coordinator.async_shutdown_websocket()
        await coordinator.async_shutdown()


@pytest.mark.parametrize("stage", ["receive", "message", "disconnect", "connect", "notify"])
@pytest.mark.usefixtures("socket_enabled")
async def test_reconnect_survives_unexpected_errors(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, stage: str
) -> None:
    """An unexpected exception cannot end the listener or expose error details."""
    from custom_components.embymedia.websocket import EmbyWebSocket

    coordinator = _coordinator(hass)
    subscriptions: list[object] = []
    secret = "signed-url-with-private-key"
    release = asyncio.Event()
    receive = EmbyWebSocket.async_run_receive_loop
    connect = EmbyWebSocket.async_connect
    disconnect = EmbyWebSocket.async_disconnect
    message = coordinator._handle_websocket_message
    raised = False

    async def socket(request: web.Request) -> web.StreamResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        subscriptions.append(await ws.receive_json())
        if len(subscriptions) == 1:
            await ws.send_json({"MessageType": "Sessions", "Data": []})
            await ws.close()
        else:
            await ws.send_json({"MessageType": "Sessions", "Data": [_session("recovered")]})
            await release.wait()
        return ws

    def fail_once(target: str) -> None:
        nonlocal raised
        if stage == target and not raised:
            raised = True
            if target == "connect":
                raise ValueError(secret)
            raise RuntimeError(secret)

    async def flaky_receive(websocket: EmbyWebSocket) -> None:
        if len(subscriptions) < 2:
            await _until(lambda: len(subscriptions) >= 1)
        fail_once("receive")
        await receive(websocket)

    async def flaky_connect(websocket: EmbyWebSocket) -> None:
        if subscriptions:
            fail_once("connect")
        await connect(websocket)

    async def flaky_disconnect(websocket: EmbyWebSocket) -> None:
        await disconnect(websocket)
        fail_once("disconnect")

    def flaky_message(kind: str, data: object) -> None:
        fail_once("message")
        message(kind, data)

    def flaky_notify(connected: bool) -> None:
        if not connected:
            fail_once("notify")

    app = web.Application()
    app.router.add_get("/embywebsocket", socket)
    with (
        patch("custom_components.embymedia.coordinator.DEFAULT_RECONNECT_INTERVAL", 0.02),
        patch.object(EmbyWebSocket, "async_run_receive_loop", flaky_receive),
        patch.object(EmbyWebSocket, "async_connect", flaky_connect),
        patch.object(EmbyWebSocket, "async_disconnect", flaky_disconnect),
        patch.object(coordinator, "_handle_websocket_message", flaky_message),
        patch.object(coordinator, "_update_library_coordinator_websocket_status", flaky_notify),
    ):
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            coordinator.client.port = server.port
            try:
                await coordinator.async_setup_websocket(session)
                await _until(lambda: coordinator.get_session("recovered") is not None)
                assert coordinator.websocket_enabled
                assert raised
                assert subscriptions == [{"MessageType": "SessionsStart", "Data": "0,500"}] * 2
                assert ("ValueError" if stage == "connect" else "RuntimeError") in caplog.text
                assert secret not in caplog.text
            finally:
                release.set()
                await coordinator.async_shutdown_websocket()
                await coordinator.async_shutdown()


async def test_stale_sessions_restore_rest_despite_successful_ping(hass: HomeAssistant) -> None:
    """A ping does not prove Sessions delivery, so expiry restores REST polling."""
    coordinator = _coordinator(hass)
    unsubscribe = coordinator.async_add_listener(lambda: None)
    coordinator._handle_websocket_connection(True)
    try:
        with patch.object(coordinator, "_push_freshness_seconds", return_value=0.05):
            for _ in range(coordinator.WEBSOCKET_STABLE_THRESHOLD):
                coordinator._handle_websocket_message("Sessions", [])
            assert coordinator.polling_disabled
            await coordinator.async_health_check()
            assert coordinator.polling_disabled
            await _until(lambda: not coordinator.polling_disabled)
            assert coordinator.update_interval == timedelta(seconds=10)
            assert not coordinator._push_is_healthy()
    finally:
        unsubscribe()
        await coordinator.async_shutdown_websocket()
        await coordinator.async_shutdown()


async def test_fresh_snapshot_extends_poll_suppression(hass: HomeAssistant) -> None:
    """An already scheduled expiry must honor a newer valid snapshot."""
    coordinator = _coordinator(hass)
    coordinator._handle_websocket_connection(True)
    try:
        for _ in range(coordinator.WEBSOCKET_STABLE_THRESHOLD):
            coordinator._handle_websocket_message("Sessions", [])
        coordinator._cancel_push_expiry()
        coordinator._handle_websocket_message("Sessions", [])
        coordinator._cancel_push_expiry()
        coordinator._check_push_expiry(dt_util.utcnow())
        assert coordinator.polling_disabled
        assert coordinator._push_expiry_unsub is not None
    finally:
        await coordinator.async_shutdown_websocket()
        await coordinator.async_shutdown()


async def test_cancellation_during_subscription_closes_socket(hass: HomeAssistant) -> None:
    """Close a partially established socket and propagate cancellation."""
    coordinator = _coordinator(hass)
    session = MagicMock()
    socket = AsyncMock(closed=False)
    socket.send_str.side_effect = asyncio.CancelledError
    session.ws_connect = AsyncMock(return_value=socket)
    with pytest.raises(asyncio.CancelledError):
        await coordinator.async_setup_websocket(session)
    socket.close.assert_awaited_once()
    assert not coordinator.websocket_enabled
    assert coordinator._websocket_receive_task is None


async def test_failed_rest_never_waits_for_websocket_retry(hass: HomeAssistant) -> None:
    """Return from REST failure without waiting for a retry on the socket."""
    coordinator = _coordinator(hass)
    coordinator.client.async_get_sessions.side_effect = EmbyConnectionError("down")
    socket = MagicMock()

    async def blocked_retry() -> None:
        await asyncio.sleep(10)

    socket.async_start_reconnect_loop = AsyncMock(side_effect=blocked_retry)
    socket.async_stop_reconnect_loop = AsyncMock()
    coordinator._websocket = socket
    coordinator._consecutive_failures = coordinator._max_consecutive_failures
    try:
        async with asyncio.timeout(0.2):
            await coordinator.async_refresh()
        assert not coordinator.last_update_success
        socket.async_start_reconnect_loop.assert_not_awaited()
    finally:
        await coordinator.async_shutdown_websocket()
        await coordinator.async_shutdown()


async def test_flapping_subscription_backs_off_until_stable(hass: HomeAssistant) -> None:
    """Single snapshots do not reset retry delay; a stable connection does."""
    coordinator = _coordinator(hass)
    socket = MagicMock()
    socket.async_connect = AsyncMock()
    socket.async_subscribe_sessions = AsyncMock()
    socket.async_disconnect = AsyncMock()
    coordinator._websocket = socket
    threshold = coordinator.WEBSOCKET_STABLE_THRESHOLD
    snapshots = iter((1, 1, 1, threshold, 1))
    delays: list[float] = []

    async def receive() -> None:
        for _ in range(next(snapshots)):
            coordinator._handle_websocket_message("Sessions", [])

    async def retry_sleep(delay: float) -> None:
        delays.append(delay)
        if len(delays) == 5:
            raise asyncio.CancelledError

    socket.async_run_receive_loop = receive
    try:
        with (
            patch.object(coordinator, "_schedule_health_check"),
            patch("custom_components.embymedia.coordinator.asyncio.sleep", retry_sleep),
            patch("custom_components.embymedia.coordinator.DEFAULT_RECONNECT_INTERVAL", 5),
            patch("custom_components.embymedia.coordinator.DEFAULT_MAX_RECONNECT_INTERVAL", 15),
            pytest.raises(asyncio.CancelledError),
        ):
            coordinator._handle_websocket_connection(True)
            await coordinator._async_websocket_receive_loop()

        assert delays == [5, 10, 15, 5, 10]
        assert socket.async_subscribe_sessions.await_count == 4
    finally:
        coordinator._websocket = None
        await coordinator.async_shutdown_websocket()
        await coordinator.async_shutdown()
