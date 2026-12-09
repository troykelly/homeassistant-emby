"""Diagnostics counters reflect real WebSocket and coordinator activity (#523).

Before #523 nothing outside metrics.py called the WebSocket or coordinator
recorders, so diagnostics always exported zeros and an empty coordinator map.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.embymedia.exceptions import EmbyConnectionError
from custom_components.embymedia.metrics import MetricsCollector
from custom_components.embymedia.websocket import EmbyWebSocket

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from pytest_homeassistant_custom_component.common import MockConfigEntry

_SECRET_MARKERS = ("server-123", "user-secret-456", "test-key", "Living Room", "Alice")


def _closer(sock: object) -> AsyncMock:
    """A ``close`` that, like aiohttp's, leaves the socket closed."""

    def mark_closed() -> None:
        sock.closed = True  # type: ignore[attr-defined]

    return AsyncMock(side_effect=mark_closed)


class _OpenSocket:
    """A connected socket that yields no frame until the test closes it."""

    def __init__(self) -> None:
        self.closed = False
        self.close = _closer(self)
        self.send_str = AsyncMock()
        self._stop = asyncio.Event()

    def __aiter__(self) -> _OpenSocket:
        return self

    async def __anext__(self) -> MagicMock:
        await self._stop.wait()
        raise StopAsyncIteration


class _FrameIterator:
    """Async iterator over a fixed list of WebSocket frames."""

    def __init__(self, frames: list[MagicMock]) -> None:
        self._frames = frames
        self.closed = False
        self.close = _closer(self)

    def __aiter__(self) -> _FrameIterator:
        return self

    async def __anext__(self) -> MagicMock:
        if not self._frames:
            raise StopAsyncIteration
        return self._frames.pop(0)


def _text(payload: object) -> MagicMock:
    return MagicMock(type=aiohttp.WSMsgType.TEXT, data=json.dumps(payload))


def _socket(session: MagicMock, metrics: MetricsCollector) -> EmbyWebSocket:
    return EmbyWebSocket(
        host="emby.local",
        port=8096,
        api_key="test-key",
        ssl=False,
        device_id="test-device",
        session=session,
        metrics=metrics,
    )


class TestWebSocketRecordsMetrics:
    """Synthetic connect, frames and disconnect reach the diagnostics export."""

    @pytest.mark.asyncio
    async def test_connect_frames_disconnect_are_exported(self) -> None:
        metrics = MetricsCollector()
        frames = [
            _text({"MessageType": "Sessions", "Data": [{"DeviceName": "Living Room"}]}),
            _text({"MessageType": "UserDataChanged", "Data": {"UserId": "user-secret-456"}}),
            MagicMock(type=aiohttp.WSMsgType.TEXT, data="{not json"),
            MagicMock(type=aiohttp.WSMsgType.CLOSED),
        ]
        session = MagicMock()
        session.ws_connect = AsyncMock(return_value=_FrameIterator(frames))
        ws = _socket(session, metrics)

        await ws.async_connect()
        assert metrics.get_websocket_stats().connected_since is not None

        await ws.async_run_receive_loop()

        exported = metrics.to_diagnostics()["websocket"]
        assert exported == {
            "messages_received": 2,
            "reconnection_count": 0,
            "error_count": 1,
            "uptime_hours": 0.0,
        }
        assert metrics.get_websocket_stats().connected_since is None
        for marker in _SECRET_MARKERS:
            assert marker not in str(metrics.to_diagnostics())

    @pytest.mark.asyncio
    async def test_explicit_disconnect_clears_uptime(self) -> None:
        metrics = MetricsCollector()
        session = MagicMock()
        session.ws_connect = AsyncMock(return_value=_FrameIterator([]))
        ws = _socket(session, metrics)

        await ws.async_connect()
        await ws.async_disconnect()

        assert metrics.get_websocket_stats().connected_since is None

    @pytest.mark.asyncio
    async def test_error_frame_counts_as_error(self) -> None:
        metrics = MetricsCollector()
        session = MagicMock()
        session.ws_connect = AsyncMock(
            return_value=_FrameIterator([MagicMock(type=aiohttp.WSMsgType.ERROR)])
        )
        ws = _socket(session, metrics)

        await ws.async_connect()
        await ws.async_run_receive_loop()

        assert metrics.get_websocket_stats().error_count == 1

    @pytest.mark.asyncio
    async def test_failed_connect_counts_as_error(self) -> None:
        metrics = MetricsCollector()
        session = MagicMock()
        session.ws_connect = AsyncMock(side_effect=aiohttp.ClientError("boom"))
        ws = _socket(session, metrics)

        with pytest.raises(aiohttp.ClientError):
            await ws.async_connect()

        stats = metrics.get_websocket_stats()
        assert stats.error_count == 1
        assert stats.connected_since is None

    @pytest.mark.asyncio
    async def test_reconnect_loop_counts_each_retry(self) -> None:
        metrics = MetricsCollector()
        session = MagicMock()
        session.ws_connect = AsyncMock(
            side_effect=[aiohttp.ClientError("a"), aiohttp.ClientError("b"), _FrameIterator([])]
        )
        ws = EmbyWebSocket(
            host="emby.local",
            port=8096,
            api_key="test-key",
            ssl=False,
            device_id="test-device",
            session=session,
            reconnect_interval=0.0,
            max_reconnect_interval=0.0,
            metrics=metrics,
        )

        await ws.async_start_reconnect_loop()

        stats = metrics.get_websocket_stats()
        assert stats.reconnection_count == 2
        assert stats.error_count == 2
        assert stats.connected_since is not None

    @pytest.mark.asyncio
    async def test_socket_without_metrics_still_works(self) -> None:
        session = MagicMock()
        session.ws_connect = AsyncMock(return_value=_FrameIterator([_text({"MessageType": "X"})]))
        ws = EmbyWebSocket(
            host="emby.local",
            port=8096,
            api_key="test-key",
            ssl=False,
            device_id="test-device",
            session=session,
        )

        await ws.async_connect()
        await ws.async_run_receive_loop()
        await ws.async_disconnect()


class TestCoordinatorsRecordMetrics:
    """Coordinator refresh success and failure reach the diagnostics export."""

    @pytest.mark.asyncio
    async def test_session_coordinator_success_and_failure(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        client = MagicMock()
        client.metrics = MetricsCollector()
        client.async_get_sessions = AsyncMock(
            side_effect=[[], EmbyConnectionError("server-123 unreachable")]
        )
        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        await coordinator.async_refresh()
        await coordinator.async_refresh()

        exported = client.metrics.to_diagnostics()["coordinators"]
        assert isinstance(exported, dict)
        assert set(exported) == {"session"}
        assert exported["session"]["updates"] == 2
        assert exported["session"]["failures"] == 1
        for marker in _SECRET_MARKERS:
            assert marker not in str(exported)

    @pytest.mark.asyncio
    async def test_server_and_library_coordinators_use_fixed_keys(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        from custom_components.embymedia.coordinator_sensors import (
            EmbyLibraryCoordinator,
            EmbyServerCoordinator,
        )

        client = MagicMock()
        client.metrics = MetricsCollector()
        client.async_get_server_info = AsyncMock(side_effect=EmbyConnectionError("down"))
        client.async_get_item_counts = AsyncMock(side_effect=EmbyConnectionError("down"))
        client.async_get_virtual_folders = AsyncMock(return_value=[])

        server = EmbyServerCoordinator(
            hass=hass,
            client=client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )
        library = EmbyLibraryCoordinator(
            hass=hass,
            client=client,
            server_id="server-123",
            config_entry=mock_config_entry,
            user_id="user-secret-456",
        )

        await server.async_refresh()
        await library.async_refresh()

        exported = client.metrics.to_diagnostics()["coordinators"]
        assert isinstance(exported, dict)
        assert set(exported) == {"server", "library"}
        assert exported["server"]["updates"] == 1
        assert exported["server"]["failures"] == 1
        assert exported["library"]["updates"] == 1
        assert exported["library"]["failures"] == 1
        for marker in _SECRET_MARKERS:
            assert marker not in str(exported)

    @pytest.mark.asyncio
    async def test_discovery_coordinator_key_has_no_user_id(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        from custom_components.embymedia.coordinator_discovery import (
            EmbyDiscoveryCoordinator,
        )

        client = MagicMock()
        client.metrics = MetricsCollector()
        client.async_get_next_up = AsyncMock(side_effect=EmbyConnectionError("down"))
        client.async_get_resumable_items = AsyncMock(return_value=[])
        client.async_get_latest_media = AsyncMock(return_value=[])
        client.async_get_suggestions = AsyncMock(return_value=[])
        client.async_get_all_user_counts = AsyncMock(return_value={})

        discovery = EmbyDiscoveryCoordinator(
            hass=hass,
            client=client,
            server_id="server-123",
            config_entry=mock_config_entry,
            user_id="user-secret-456",
            user_name="Alice",
        )

        with pytest.raises(UpdateFailed):
            await discovery._async_update_data()

        exported = client.metrics.to_diagnostics()["coordinators"]
        assert isinstance(exported, dict)
        assert set(exported) == {"discovery"}
        assert exported["discovery"]["failures"] == 1
        for marker in _SECRET_MARKERS:
            assert marker not in str(exported)


class TestCoordinatorWiresWebSocketMetrics:
    """The session coordinator hands the client collector to its WebSocket."""

    @pytest.mark.asyncio
    async def test_setup_websocket_records_connect(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

        mock_config_entry.add_to_hass(hass)
        client = MagicMock()
        client.metrics = MetricsCollector()
        client.host = "emby.local"
        client.port = 8096
        client.api_key = "test-key"
        client.ssl = False
        session = MagicMock()
        session.ws_connect = AsyncMock(return_value=_OpenSocket())

        coordinator = EmbyDataUpdateCoordinator(
            hass=hass,
            client=client,
            server_id="server-123",
            server_name="Test Server",
            config_entry=mock_config_entry,
        )

        await coordinator.async_setup_websocket(session)
        assert client.metrics.get_websocket_stats().connected_since is not None

        await coordinator.async_shutdown_websocket()
        assert client.metrics.get_websocket_stats().connected_since is None


class _RaisingSocket:
    """A connected socket whose receive iterator fails with a client error."""

    def __init__(self) -> None:
        self.closed = False
        self.close = _closer(self)

    def __aiter__(self) -> _RaisingSocket:
        return self

    async def __anext__(self) -> MagicMock:
        raise aiohttp.ClientError("connection reset")


class TestConnectionUptimeSemantics:
    """``connected_since`` tracks the current live socket only (#523 review)."""

    @pytest.mark.asyncio
    async def test_cancelled_receive_loop_keeps_uptime_while_socket_open(self) -> None:
        metrics = MetricsCollector()
        session = MagicMock()
        session.ws_connect = AsyncMock(return_value=_OpenSocket())
        ws = _socket(session, metrics)

        await ws.async_connect()
        task = asyncio.create_task(ws.async_run_receive_loop())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert ws.connected
        assert metrics.get_websocket_stats().connected_since is not None

    @pytest.mark.asyncio
    async def test_cancelled_receive_loop_clears_uptime_when_socket_closed(self) -> None:
        metrics = MetricsCollector()
        sock = _OpenSocket()
        session = MagicMock()
        session.ws_connect = AsyncMock(return_value=sock)
        ws = _socket(session, metrics)

        await ws.async_connect()
        task = asyncio.create_task(ws.async_run_receive_loop())
        await asyncio.sleep(0)
        sock.closed = True
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert metrics.get_websocket_stats().connected_since is None

    @pytest.mark.asyncio
    async def test_receive_error_exit_clears_uptime(self) -> None:
        metrics = MetricsCollector()
        session = MagicMock()
        session.ws_connect = AsyncMock(return_value=_RaisingSocket())
        ws = _socket(session, metrics)

        await ws.async_connect()
        with pytest.raises(aiohttp.ClientError):
            await ws.async_run_receive_loop()

        assert metrics.get_websocket_stats().connected_since is None

    @pytest.mark.asyncio
    async def test_failed_reconnect_after_connection_clears_stale_uptime(self) -> None:
        metrics = MetricsCollector()
        session = MagicMock()
        old = _OpenSocket()
        session.ws_connect = AsyncMock(side_effect=[old, aiohttp.ClientError("down")])
        ws = _socket(session, metrics)

        await ws.async_connect()
        assert metrics.get_websocket_stats().connected_since is not None
        old.closed = True

        with pytest.raises(aiohttp.ClientError):
            await ws.async_connect()

        assert not ws.connected
        assert metrics.get_websocket_stats().connected_since is None
        assert metrics.to_diagnostics()["websocket"]["uptime_hours"] == 0.0

    @pytest.mark.asyncio
    async def test_timed_out_reconnect_after_connection_clears_stale_uptime(self) -> None:
        metrics = MetricsCollector()
        session = MagicMock()
        old = _OpenSocket()
        session.ws_connect = AsyncMock(side_effect=[old, TimeoutError()])
        ws = _socket(session, metrics)

        await ws.async_connect()
        old.closed = True
        with pytest.raises(aiohttp.ClientError):
            await ws.async_connect()

        assert metrics.get_websocket_stats().connected_since is None

    @pytest.mark.asyncio
    async def test_successful_reconnect_restarts_uptime(self) -> None:
        metrics = MetricsCollector()
        session = MagicMock()
        old = _OpenSocket()
        session.ws_connect = AsyncMock(side_effect=[old, _OpenSocket()])
        ws = _socket(session, metrics)

        await ws.async_connect()
        stats = metrics.get_websocket_stats()
        stats.connected_since = 1.0  # A connection from long ago.
        old.closed = True

        await ws.async_connect()

        assert stats.connected_since is not None
        assert stats.connected_since > 1.0

    @pytest.mark.asyncio
    async def test_superseded_reader_exit_keeps_new_connection_uptime(self) -> None:
        metrics = MetricsCollector()
        old, new = _OpenSocket(), _OpenSocket()
        session = MagicMock()
        session.ws_connect = AsyncMock(side_effect=[old, new])
        ws = _socket(session, metrics)

        await ws.async_connect()
        reader = asyncio.create_task(ws.async_run_receive_loop())
        await asyncio.sleep(0)
        old.closed = True
        await ws.async_connect()  # Reconnect before the old reader has exited.
        old._stop.set()
        await reader

        assert ws.connected
        assert metrics.get_websocket_stats().connected_since is not None


class TestMessageCounter:
    """The message counter takes no unused argument (#523 review)."""

    def test_record_websocket_message_takes_no_message_type(self) -> None:
        metrics = MetricsCollector()

        metrics.record_websocket_message()
        metrics.record_websocket_message()

        assert metrics.get_websocket_stats().messages_received == 2


def _discovery_client() -> MagicMock:
    client = MagicMock()
    client.metrics = MetricsCollector()
    client.async_get_next_up = AsyncMock(return_value=[])
    client.async_get_resumable_items = AsyncMock(return_value=[])
    client.async_get_latest_media = AsyncMock(return_value=[])
    client.async_get_suggestions = AsyncMock(return_value=[])
    client.async_get_all_user_counts = AsyncMock(
        return_value={
            "favorites_count": 0,
            "played_count": 0,
            "resumable_count": 0,
            "playlist_count": 0,
        }
    )
    return client


class TestDiscoveryCounterSemantics:
    """Discovery counts remote fetches only, aggregated over all users (#523 review)."""

    @pytest.mark.asyncio
    async def test_cache_hit_is_not_recorded_as_update(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        from custom_components.embymedia.coordinator_discovery import (
            EmbyDiscoveryCoordinator,
        )

        client = _discovery_client()
        discovery = EmbyDiscoveryCoordinator(
            hass=hass,
            client=client,
            server_id="server-123",
            config_entry=mock_config_entry,
            user_id="user-secret-456",
            user_name="Alice",
        )

        await discovery._async_update_data()
        await discovery._async_update_data()  # Served from the discovery cache.

        assert client.async_get_next_up.await_count == 1
        assert discovery.get_cache_stats()["hits"] == 1
        exported = client.metrics.to_diagnostics()["coordinators"]
        assert isinstance(exported, dict)
        assert exported["discovery"]["updates"] == 1
        assert exported["discovery"]["failures"] == 0

    @pytest.mark.asyncio
    async def test_forced_refresh_is_recorded(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        from custom_components.embymedia.coordinator_discovery import (
            EmbyDiscoveryCoordinator,
        )

        client = _discovery_client()
        discovery = EmbyDiscoveryCoordinator(
            hass=hass,
            client=client,
            server_id="server-123",
            config_entry=mock_config_entry,
            user_id="user-secret-456",
        )

        await discovery._async_update_data()
        await discovery.async_force_refresh()

        exported = client.metrics.to_diagnostics()["coordinators"]
        assert isinstance(exported, dict)
        assert exported["discovery"]["updates"] == 2

    @pytest.mark.asyncio
    async def test_per_user_coordinators_share_one_key(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        from custom_components.embymedia.coordinator_discovery import (
            EmbyDiscoveryCoordinator,
        )

        client = _discovery_client()
        users = (("user-secret-456", "Alice"), ("user-secret-789", "Bob"))
        coordinators = [
            EmbyDiscoveryCoordinator(
                hass=hass,
                client=client,
                server_id="server-123",
                config_entry=mock_config_entry,
                user_id=user_id,
                user_name=user_name,
            )
            for user_id, user_name in users
        ]

        for coordinator in coordinators:
            await coordinator._async_update_data()

        exported = client.metrics.to_diagnostics()["coordinators"]
        assert isinstance(exported, dict)
        assert set(exported) == {"discovery"}
        assert exported["discovery"]["updates"] == 2
        for marker in (*_SECRET_MARKERS, "user-secret-789", "Bob"):
            assert marker not in str(exported)
