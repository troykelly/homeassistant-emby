"""WebSocket client for Emby server."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import aiohttp

if TYPE_CHECKING:
    from .metrics import MetricsCollector

_LOGGER = logging.getLogger(__name__)

# Default reconnection settings
DEFAULT_RECONNECT_INTERVAL = 5.0  # seconds
DEFAULT_MAX_RECONNECT_INTERVAL = 300.0  # 5 minutes
# Maximum consecutive JSON decode errors before disconnecting
MAX_JSON_DECODE_ERRORS = 10
# Deadline for the WebSocket upgrade handshake (#375).
WS_CONNECT_TIMEOUT = 10.0  # seconds


class WebSocketConnectError(aiohttp.ClientError):
    """WebSocket connect failure carrying no URL (and so no API key).

    aiohttp's own errors embed the full request URL in their text, and the
    connection URL carries the key as a query parameter. This error keeps only
    the exception type and, when known, the HTTP status.
    """


class EmbyWebSocket:
    """WebSocket client for Emby server.

    Handles WebSocket connection, automatic reconnection,
    and message dispatching to the coordinator.

    Attributes:
        host: Emby server host.
        port: Emby server port.
        api_key: Authentication API key.
        ssl: Whether to use SSL.
        device_id: Unique device ID for this connection.
    """

    def __init__(
        self,
        host: str,
        port: int,
        api_key: str,
        ssl: bool,
        device_id: str,
        session: aiohttp.ClientSession,
        reconnect_interval: float = DEFAULT_RECONNECT_INTERVAL,
        max_reconnect_interval: float = DEFAULT_MAX_RECONNECT_INTERVAL,
        metrics: MetricsCollector | None = None,
    ) -> None:
        """Initialize WebSocket client.

        Args:
            host: Emby server hostname.
            port: Emby server port.
            api_key: API key for authentication.
            ssl: Whether to use SSL/TLS.
            device_id: Unique device identifier for this client.
            session: aiohttp ClientSession for connections.
            reconnect_interval: Initial reconnection interval in seconds.
            max_reconnect_interval: Maximum reconnection interval in seconds.
            metrics: Optional collector for diagnostics counters (#523). Only
                counts and timestamps are recorded, never message content.
        """
        self.host = host
        self.port = port
        self.api_key = api_key
        self.ssl = ssl
        self.device_id = device_id
        self._session = session
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._message_callback: Callable[[str, Any], None] | None = None
        self._connection_callback: Callable[[bool], None] | None = None
        self._reconnect_interval = reconnect_interval
        self._max_reconnect_interval = max_reconnect_interval
        self._reconnecting = False
        self._stop_reconnect = False
        self._reconnect_lock = asyncio.Lock()
        self._connect_lock = asyncio.Lock()
        # Bumped by every disconnect so a handshake it overtook is discarded.
        self._disconnect_count = 0
        self._json_decode_errors = 0
        self._metrics = metrics

    @property
    def connected(self) -> bool:
        """Return True if WebSocket is connected."""
        return self._ws is not None and not self._ws.closed

    @property
    def reconnecting(self) -> bool:
        """Return True if attempting to reconnect."""
        return self._reconnecting

    def _build_connection_url(self) -> str:
        """Build the WebSocket connection URL.

        Returns:
            The WebSocket URL with authentication parameters.
        """
        protocol = "wss" if self.ssl else "ws"
        # URL encode the API key in case it contains special characters
        encoded_api_key = quote(self.api_key, safe="")
        encoded_device_id = quote(self.device_id, safe="")

        return (
            f"{protocol}://{self.host}:{self.port}/embywebsocket"
            f"?api_key={encoded_api_key}&deviceId={encoded_device_id}"
        )

    async def async_connect(self) -> None:
        """Establish WebSocket connection.

        A live socket is never replaced: while connected this does nothing, so
        its reader keeps owning it. A socket whose handshake is overtaken by
        ``async_disconnect`` is closed instead of being installed (#523).

        Raises:
            aiohttp.ClientError: If connection fails.
        """
        disconnects = self._disconnect_count
        async with self._connect_lock:
            if not self.connected and disconnects == self._disconnect_count:
                await self._async_open_socket(disconnects)

    async def _async_open_socket(self, disconnects: int) -> None:
        """Open and install a new socket; the caller holds the connect lock.

        Args:
            disconnects: Disconnect count when the connect was requested.

        Raises:
            aiohttp.ClientError: If connection fails.
        """
        url = self._build_connection_url()
        # Log the endpoint without the query string: the key never reaches the log,
        # raw or percent-encoded.
        _LOGGER.debug(
            "Connecting to WebSocket: %s://%s:%s/embywebsocket",
            "wss" if self.ssl else "ws",
            self.host,
            self.port,
        )

        try:
            # The shared session carries no handshake deadline of its own (#375).
            async with asyncio.timeout(WS_CONNECT_TIMEOUT):
                ws = await self._session.ws_connect(
                    url,
                    heartbeat=30,
                )
            if disconnects != self._disconnect_count:
                await self._async_close_socket(ws)
                return
            self._ws = ws
            self._json_decode_errors = 0
            _LOGGER.info("WebSocket connected to Emby server")
            if self._metrics is not None:
                self._metrics.record_websocket_connect()

            if self._connection_callback:
                self._connection_callback(True)

        # ServerTimeoutError subclasses TimeoutError: intended, and still redacted.
        except TimeoutError:
            self._ws = None
            self._record_error()
            self._record_disconnect()
            _LOGGER.error("Timed out connecting to Emby WebSocket")
            raise WebSocketConnectError("TimeoutError") from None

        except aiohttp.ClientError as err:
            self._ws = None
            self._record_error()
            self._record_disconnect()
            _LOGGER.error("Failed to connect to Emby WebSocket")
            # Never re-raise aiohttp's error: its text includes the keyed URL.
            status = getattr(err, "status", None)
            detail = f" (HTTP {status})" if status is not None else ""
            raise WebSocketConnectError(f"{type(err).__name__}{detail}") from None

    async def async_disconnect(self) -> None:
        """Close WebSocket connection."""
        self._disconnect_count += 1
        ws = self._ws
        if ws is not None:
            was_open = not ws.closed
            await self._async_close_socket(ws)
            if was_open:
                _LOGGER.info("WebSocket disconnected")

        if self._ws is not ws:
            # A newer connection was installed while the old one was closing.
            return
        self._ws = None
        self._record_disconnect()

        if self._connection_callback:
            self._connection_callback(False)

    async def async_subscribe_sessions(self, interval_ms: int = 1500) -> None:
        """Subscribe to session updates.

        Args:
            interval_ms: Update interval in milliseconds.

        Raises:
            RuntimeError: If not connected.
        """
        if not self.connected:
            raise RuntimeError("WebSocket is not connected")

        message = json.dumps(
            {
                "MessageType": "SessionsStart",
                "Data": f"0,{interval_ms}",
            }
        )

        await self._ws.send_str(message)  # type: ignore[union-attr]
        _LOGGER.debug("Subscribed to session updates (interval: %dms)", interval_ms)

    async def async_unsubscribe_sessions(self) -> None:
        """Unsubscribe from session updates.

        Raises:
            RuntimeError: If not connected.
        """
        if not self.connected:
            raise RuntimeError("WebSocket is not connected")

        message = json.dumps(
            {
                "MessageType": "SessionsStop",
                "Data": "",
            }
        )

        await self._ws.send_str(message)  # type: ignore[union-attr]
        _LOGGER.debug("Unsubscribed from session updates")

    def set_message_callback(
        self,
        callback: Callable[[str, Any], None],
    ) -> None:
        """Set callback for received messages.

        Args:
            callback: Function to call with (message_type, data).
        """
        self._message_callback = callback

    def set_connection_callback(
        self,
        callback: Callable[[bool], None],
    ) -> None:
        """Set callback for connection state changes.

        Args:
            callback: Function to call with connection state (True=connected).
        """
        self._connection_callback = callback

    def _process_message(self, msg: aiohttp.WSMessage) -> bool:
        """Process a received WebSocket message.

        Args:
            msg: The WebSocket message to process.

        Returns:
            True if processing should continue, False to disconnect.
        """
        if msg.type == aiohttp.WSMsgType.TEXT:
            try:
                data = json.loads(msg.data)
                if not isinstance(data, dict):
                    # Valid JSON but not an envelope object: log and keep the socket open.
                    _LOGGER.warning("Ignoring non-object WebSocket message: %s", msg.data[:100])
                    return True
                message_type = data.get("MessageType", "Unknown")
                message_data = data.get("Data")

                _LOGGER.debug("Received WebSocket message: %s", message_type)
                # Reset error counter on successful parse
                self._json_decode_errors = 0
                if self._metrics is not None:
                    self._metrics.record_websocket_message()

                if self._message_callback:
                    self._message_callback(message_type, message_data)

            except json.JSONDecodeError:
                self._json_decode_errors += 1
                self._record_error()
                _LOGGER.warning(
                    "Received malformed JSON from WebSocket (%d/%d): %s",
                    self._json_decode_errors,
                    MAX_JSON_DECODE_ERRORS,
                    msg.data[:100],
                )
                if self._json_decode_errors >= MAX_JSON_DECODE_ERRORS:
                    _LOGGER.error("Too many JSON decode errors, disconnecting WebSocket")
                    return False

        elif msg.type == aiohttp.WSMsgType.CLOSED:
            _LOGGER.info("WebSocket connection closed by server")
            return False

        elif msg.type == aiohttp.WSMsgType.ERROR:
            _LOGGER.error("WebSocket error received")
            self._record_error()
            return False

        return True

    def _record_error(self) -> None:
        """Count one WebSocket error for diagnostics (#523)."""
        if self._metrics is not None:
            self._metrics.record_websocket_error()

    def _record_disconnect(self) -> None:
        """Stop reporting uptime: no socket is live any more (#523)."""
        if self._metrics is not None:
            self._metrics.record_websocket_disconnect()

    async def _async_receive_loop(self) -> None:
        """Receive and process WebSocket messages.

        Loops until the connection is closed or an error occurs. Any exit other
        than cancellation closes this socket.
        """
        ws = self._ws
        if ws is None:
            return

        try:
            async for msg in ws:
                if not self._process_message(msg):
                    break
        except asyncio.CancelledError:
            # Cancelling the reader does not close the socket. Uptime ends only
            # when the socket itself has closed (#523); a later explicit
            # disconnect clears it otherwise.
            if ws.closed:
                self._release_heartbeat(ws)
                self._record_reader_exit(ws)
            raise
        except BaseException:
            await self._async_end_connection(ws)
            raise
        # A normal exit (server close, error frame, too many bad frames) ends
        # the connection: the caller reconnects or falls back to polling.
        await self._async_end_connection(ws)

    async def _async_end_connection(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """Close a socket its reader is abandoning, then end its uptime.

        Uptime is kept if the socket could not be closed (#523).
        """
        try:
            await self._async_close_socket(ws)
        except (aiohttp.ClientError, OSError) as err:
            _LOGGER.warning("Failed to close WebSocket: %s", type(err).__name__)
        finally:
            if ws.closed:
                self._record_reader_exit(ws)

    async def _async_close_socket(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """Close a socket if it is open, leaving no heartbeat timer behind.

        Every close goes through here. The release follows ``close()``, even a
        failed or cancelled one, because that is where the timer comes back.
        """
        try:
            if not ws.closed:
                await ws.close()
        finally:
            if ws.closed:
                self._release_heartbeat(ws)

    @staticmethod
    def _release_heartbeat(ws: aiohttp.ClientWebSocketResponse) -> None:
        """Cancel the heartbeat of a closed socket (aio-libs/aiohttp#14125).

        aiohttp 3.14 cancels the heartbeat as ``close()`` starts, then re-arms it
        when the peer's close reply arrives. The live timer would later ping a
        dead socket. No public API cancels it, and cancelling before ``close()``
        is too early, so call aiohttp's own idempotent canceller afterwards. It
        is a no-op where the timer was not re-armed (3.13).
        """
        cancel: Callable[[], None] | None = getattr(ws, "_cancel_heartbeat", None)
        if cancel is not None:
            cancel()

    def _record_reader_exit(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """Record a disconnect unless a newer socket has replaced this one."""
        if self._ws is None or self._ws is ws:
            self._record_disconnect()

    async def async_run_receive_loop(self) -> None:
        """Public wrapper for the receive loop.

        This method should be called to start receiving messages.
        It wraps the internal receive loop with proper exception handling.
        """
        await self._async_receive_loop()

    async def async_start_reconnect_loop(self) -> None:
        """Start the reconnection loop.

        Connects to the WebSocket and automatically reconnects on failure
        with exponential backoff. Uses locking to prevent concurrent reconnection attempts.
        """
        # Use lock to prevent concurrent reconnection attempts
        if self._reconnect_lock.locked():
            _LOGGER.debug("Reconnection already in progress, skipping")
            return

        async with self._reconnect_lock:
            self._stop_reconnect = False
            interval = self._reconnect_interval

            while not self._stop_reconnect:
                try:
                    self._reconnecting = not self.connected
                    await self.async_connect()
                    self._reconnecting = False
                    interval = self._reconnect_interval  # Reset on success
                    break

                except aiohttp.ClientError:
                    self._reconnecting = True
                    if self._metrics is not None:
                        self._metrics.record_websocket_reconnect()
                    _LOGGER.warning(
                        "WebSocket connection failed, retrying in %.1f seconds",
                        interval,
                    )

                    if self._stop_reconnect:
                        break

                    await asyncio.sleep(interval)
                    interval = min(interval * 2, self._max_reconnect_interval)

            self._reconnecting = False

    async def async_stop_reconnect_loop(self) -> None:
        """Stop the reconnection loop and disconnect."""
        self._stop_reconnect = True
        self._reconnecting = False
        await self.async_disconnect()


__all__ = ["EmbyWebSocket"]
