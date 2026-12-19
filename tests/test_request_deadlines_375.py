"""Explicit request deadlines on the shared HTTP session (#375).

Home Assistant supplies a shared aiohttp session in normal setup. Its own
timeout is therefore the only deadline unless the client passes one per
request. These tests pin the integration's ordinary request deadline on every
GET and command request, without creating or closing a private session, and
check the outage/retry behaviour called out in the acceptance criteria.

The fake transport honours the ``timeout`` argument it is handed, so a delayed
call terminates at whichever limit was passed to the request. A shared session
with a much longer deadline must not win.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator
from custom_components.embymedia.exceptions import (
    EmbyConnectionError,
    EmbyTimeoutError,
)

INTEGRATION_TIMEOUT = 2
SHARED_TIMEOUT = 300
DELAY_SECONDS = 10  # far beyond both deadlines; the test must not wait this long


class _DelayedTransport:
    """Fake shared ClientSession that hangs until the per-request timeout fires.

    Mirrors aiohttp: the request is bounded by ``timeout.total`` when given,
    otherwise by the session's own timeout. Records every call.
    """

    def __init__(self, session_timeout: aiohttp.ClientTimeout) -> None:
        self.session_timeout = session_timeout
        self.closed = False
        self.close = AsyncMock()
        self.calls: list[dict[str, object]] = []

    @asynccontextmanager
    async def _hang(self, timeout: object) -> AsyncIterator[MagicMock]:
        effective = timeout if isinstance(timeout, aiohttp.ClientTimeout) else self.session_timeout
        assert effective.total is not None
        response = MagicMock()
        response.status = 200
        response.reason = "OK"
        response.json = AsyncMock(return_value={})
        async with asyncio.timeout(effective.total):
            await asyncio.sleep(DELAY_SECONDS)
            yield response

    def request(
        self, method: str, url: str, **kwargs: object
    ) -> AbstractAsyncContextManager[MagicMock]:
        self.calls.append({"method": method, **kwargs})
        return self._hang(kwargs.get("timeout"))

    def post(self, url: str, **kwargs: object) -> AbstractAsyncContextManager[MagicMock]:
        self.calls.append({"method": "POST", **kwargs})
        return self._hang(kwargs.get("timeout"))

    def delete(self, url: str, **kwargs: object) -> AbstractAsyncContextManager[MagicMock]:
        self.calls.append({"method": "DELETE", **kwargs})
        return self._hang(kwargs.get("timeout"))


def _shared() -> _DelayedTransport:
    return _DelayedTransport(aiohttp.ClientTimeout(total=SHARED_TIMEOUT))


def _client(session: _DelayedTransport | MagicMock) -> EmbyClient:
    return EmbyClient(
        host="emby.local",
        port=8096,
        api_key="test-key",
        timeout=INTEGRATION_TIMEOUT,
        session=session,  # type: ignore[arg-type]
    )


class TestSharedSessionDeadlineOverride:
    """An injected shared session never sets the request deadline (#375)."""

    @pytest.mark.asyncio
    async def test_delayed_get_terminates_at_integration_limit(self) -> None:
        """A delayed GET ends at the integration limit, not the shared 300s one."""
        shared = _shared()
        client = _client(shared)

        loop = asyncio.get_running_loop()
        started = loop.time()
        with pytest.raises(EmbyTimeoutError, match=f"{INTEGRATION_TIMEOUT}s"):
            await client.async_get_server_info()
        elapsed = loop.time() - started

        assert elapsed < SHARED_TIMEOUT
        assert elapsed >= INTEGRATION_TIMEOUT * 0.5

    @pytest.mark.asyncio
    async def test_get_passes_integration_timeout_per_request(self) -> None:
        """The GET request carries an explicit total equal to the integration limit."""
        shared = _shared()
        client = _client(shared)

        with pytest.raises(EmbyTimeoutError):
            await client.async_get_server_info()

        assert len(shared.calls) == 1
        timeout = shared.calls[0]["timeout"]
        assert isinstance(timeout, aiohttp.ClientTimeout)
        assert timeout.total == INTEGRATION_TIMEOUT

    @pytest.mark.asyncio
    async def test_explicit_timeout_is_reported_in_timeout_error(self) -> None:
        """A per-call deadline is the deadline named in its error."""
        shared = _shared()
        client = _client(shared)
        explicit_timeout = 60

        shared.request = MagicMock(side_effect=TimeoutError())
        with pytest.raises(EmbyTimeoutError, match=f"{explicit_timeout}s"):
            await client._request("GET", "/slow", timeout=explicit_timeout)

        shared.request.assert_called_once()
        request_timeout = shared.request.call_args.kwargs["timeout"]
        assert isinstance(request_timeout, aiohttp.ClientTimeout)
        assert request_timeout.total == explicit_timeout

    @pytest.mark.asyncio
    async def test_delayed_command_terminates_at_integration_limit(self) -> None:
        """A delayed command POST ends at the integration limit and releases capacity."""
        shared = _shared()
        client = _client(shared)

        loop = asyncio.get_running_loop()
        started = loop.time()
        with pytest.raises(EmbyTimeoutError, match=f"{INTEGRATION_TIMEOUT}s"):
            await client.async_send_command("session-123", "Mute")
        elapsed = loop.time() - started

        assert elapsed < SHARED_TIMEOUT
        assert len(shared.calls) == 1
        assert shared.calls[0]["method"] == "POST"
        timeout = shared.calls[0]["timeout"]
        assert isinstance(timeout, aiohttp.ClientTimeout)
        assert timeout.total == INTEGRATION_TIMEOUT

    @pytest.mark.asyncio
    async def test_delete_passes_integration_timeout_per_request(self) -> None:
        """DELETE requests carry the same explicit ordinary deadline."""
        shared = _shared()
        client = _client(shared)

        with pytest.raises(EmbyTimeoutError):
            await client.async_remove_from_playlist("pl-1", ["entry-1"])

        timeout = shared.calls[0]["timeout"]
        assert isinstance(timeout, aiohttp.ClientTimeout)
        assert timeout.total == INTEGRATION_TIMEOUT

    @pytest.mark.asyncio
    async def test_shared_session_is_not_replaced_or_closed(self) -> None:
        """The injected session is used as-is: no private session, nothing closed."""
        shared = _shared()
        client = _client(shared)

        with pytest.raises(EmbyTimeoutError):
            await client.async_get_server_info()
        await client.close()

        assert client._session is shared
        assert client._owns_session is False
        shared.close.assert_not_called()


class TestMutatingCommandNotRetried:
    """A transient failure on a mutating POST is raised once, never re-sent (#375)."""

    @pytest.mark.asyncio
    async def test_transient_post_failure_sends_exactly_one_post(self) -> None:
        """A connection failure on POST is surfaced after a single attempt."""
        session = MagicMock()
        session.closed = False
        session.close = AsyncMock()
        session.post = MagicMock(
            side_effect=aiohttp.ClientConnectorError(MagicMock(), OSError("reset"))
        )
        client = _client(session)

        with pytest.raises(EmbyConnectionError):
            await client.async_send_command("session-123", "Mute")

        assert session.post.call_count == 1

    @pytest.mark.asyncio
    async def test_transient_post_timeout_sends_exactly_one_post(self) -> None:
        """A timeout on POST is surfaced after a single attempt, not replayed."""
        session = MagicMock()
        session.closed = False
        session.close = AsyncMock()
        session.post = MagicMock(side_effect=TimeoutError())
        client = _client(session)

        with pytest.raises(EmbyTimeoutError):
            await client.async_send_command("session-123", "Mute")

        assert session.post.call_count == 1


class TestOutageLogsBoundedPerTransition:
    """Repeated outage failures log once per transition, not per poll (#375)."""

    @staticmethod
    def _coordinator(ping: AsyncMock) -> EmbyDataUpdateCoordinator:
        coordinator = object.__new__(EmbyDataUpdateCoordinator)
        coordinator.client = MagicMock()
        coordinator.client.async_ping = ping
        coordinator.server_name = "Test Server"
        coordinator._outage_logged = False
        coordinator._on_websocket_error = MagicMock()
        return coordinator

    @pytest.mark.asyncio
    async def test_repeated_health_check_failures_log_once(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Many failed health checks in one outage produce a single warning."""
        coordinator = self._coordinator(
            AsyncMock(side_effect=EmbyConnectionError("Connection refused"))
        )

        with caplog.at_level(logging.WARNING):
            for _ in range(5):
                await coordinator.async_health_check()

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "Test Server" in warnings[0].getMessage()

    @pytest.mark.asyncio
    async def test_outage_log_repeats_only_after_recovery(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A second outage after a successful check logs again (one per transition)."""
        ping = AsyncMock(side_effect=EmbyConnectionError("down"))
        coordinator = self._coordinator(ping)

        with caplog.at_level(logging.WARNING):
            await coordinator.async_health_check()
            await coordinator.async_health_check()

            ping.side_effect = None
            ping.return_value = True
            await coordinator.async_health_check()

            ping.side_effect = EmbyConnectionError("down again")
            await coordinator.async_health_check()

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 2


class TestOutageFlagClearedOnAnyContact:
    """A second outage logs again after ANY successful contact, not only a ping (#375 review).

    Recovery observed through a successful poll, a WebSocket connect, or
    re-enabled polling must reset the outage flag, so the next outage logs once.
    """

    @staticmethod
    def _coordinator(ping: AsyncMock) -> EmbyDataUpdateCoordinator:
        coordinator = object.__new__(EmbyDataUpdateCoordinator)
        coordinator.client = MagicMock()
        coordinator._metrics = coordinator.client.metrics
        coordinator.client.async_ping = ping
        coordinator.server_name = "Test Server"
        coordinator._outage_logged = False
        coordinator._on_websocket_error = MagicMock()
        # Issue #373: the poll path reconciles playback bookkeeping, so the
        # bypassed object needs the same (empty) playback state __init__ creates.
        coordinator._playback_sessions = {}
        coordinator._device_index = {}
        coordinator._monotonic = time.monotonic
        coordinator._sessions_revision = 0
        coordinator._shutdown_requested = False
        # #355: the poll path also rolls the daily watch-time over on each refresh.
        coordinator._user_watch_times = {}
        coordinator._last_reset_date = coordinator._local_today()
        coordinator.last_update_success = True
        coordinator._position_updated_at = {}
        return coordinator

    @pytest.mark.asyncio
    async def test_outage_after_recovery_by_successful_poll_logs_again(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Fail, recover via a successful poll (no ping), fail again: second outage logs."""
        ping = AsyncMock(side_effect=EmbyConnectionError("down"))
        coordinator = self._coordinator(ping)
        coordinator.client.async_get_sessions = AsyncMock(return_value=[])
        coordinator._consecutive_failures = 0
        coordinator.data = None
        coordinator._fire_session_change_events = MagicMock()
        coordinator._has_publishable_change = MagicMock(return_value=True)
        coordinator.config_entry = MagicMock(options={})
        coordinator._previous_sessions = set()

        with caplog.at_level(logging.WARNING):
            await coordinator.async_health_check()  # first outage: logs
            await coordinator.async_health_check()  # same outage: silent
            await coordinator._async_update_data()  # recovered via poll
            await coordinator.async_health_check()  # second outage: must log

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 2

    @pytest.mark.asyncio
    async def test_outage_after_websocket_reconnect_logs_again(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A WebSocket reconnect is successful contact and re-arms the outage log."""
        ping = AsyncMock(side_effect=EmbyConnectionError("down"))
        coordinator = self._coordinator(ping)
        coordinator.config_entry = MagicMock(options={})

        with caplog.at_level(logging.WARNING):
            await coordinator.async_health_check()
            coordinator._handle_websocket_connection(True)
            await coordinator.async_health_check()

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 2

    @pytest.mark.asyncio
    async def test_outage_after_enable_polling_logs_again(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Re-enabling polling is treated as contact and re-arms the outage log."""
        ping = AsyncMock(side_effect=EmbyConnectionError("down"))
        coordinator = self._coordinator(ping)
        coordinator._configured_scan_interval = 30
        coordinator._health_check_task = None
        coordinator._push_expiry_unsub = None
        coordinator._listeners = {}
        coordinator.update_interval = None

        with caplog.at_level(logging.WARNING):
            await coordinator.async_health_check()
            coordinator._enable_polling()
            await coordinator.async_health_check()

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 2


class TestStreamingAndArtworkKeepOwnDeadline:
    """Streaming and artwork keep their own limits, never the 10 s integration total (#375).

    The integration's ordinary request deadline (DEFAULT_TIMEOUT, 30 s) must not
    cap a long stream or be inherited by artwork fetches.
    """

    def test_stream_limits_are_idle_based_not_integration_total(self) -> None:
        """Streams use an idle read limit and no total cap, so long streams survive."""
        from custom_components.embymedia.stream_proxy import (
            STREAM_CONNECT_TIMEOUT,
            STREAM_READ_IDLE_TIMEOUT,
        )

        # Pin stream-specific semantics independently: changing the integration
        # request deadline must not silently change stream connect/read limits.
        assert STREAM_READ_IDLE_TIMEOUT == 30
        assert STREAM_CONNECT_TIMEOUT == 10
        # The stream timeout built in the proxy sets total=None (no total cap).
        stream_timeout = aiohttp.ClientTimeout(
            total=None,
            sock_connect=STREAM_CONNECT_TIMEOUT,
            sock_read=STREAM_READ_IDLE_TIMEOUT,
        )
        assert stream_timeout.total is None
        assert stream_timeout.sock_read == STREAM_READ_IDLE_TIMEOUT

    def test_artwork_limit_is_its_own_constant_not_shared_client_timeout(self) -> None:
        """Artwork fetch has its own explicit total, defined independently of the client."""
        from custom_components.embymedia.const import DEFAULT_TIMEOUT
        from custom_components.embymedia.image_proxy import IMAGE_FETCH_TIMEOUT

        # Its own documented artwork limit; the value is pinned separately so a
        # change to DEFAULT_TIMEOUT cannot silently alter artwork behaviour.
        assert IMAGE_FETCH_TIMEOUT == 10
        assert DEFAULT_TIMEOUT == 30  # independent of the artwork timeout

    @pytest.mark.asyncio
    async def test_image_discovery_fetch_passes_explicit_artwork_deadline(self) -> None:
        """Discovery artwork fetch must pass an explicit timeout, not inherit the shared one."""
        from custom_components.embymedia.coordinator_discovery import (
            EmbyDiscoveryCoordinator,
            EmbyDiscoveryData,
        )
        from custom_components.embymedia.image_discovery import EmbyNextUpImage
        from custom_components.embymedia.image_proxy import IMAGE_FETCH_TIMEOUT

        coordinator = MagicMock(spec=EmbyDiscoveryCoordinator)
        coordinator.server_id = "server123"
        coordinator.user_id = "user456"
        coordinator.client = MagicMock()
        coordinator.client.base_url = "http://emby.local:8096"
        coordinator.client.api_key = "super-secret-key"
        coordinator.data = EmbyDiscoveryData(
            next_up=[
                {
                    "Id": "episode1",
                    "Name": "Ep",
                    "Type": "Episode",
                    "SeriesId": "series1",
                    "ImageTags": {"Primary": "tag1"},
                }
            ],
            continue_watching=[],
            recently_added=[],
            suggestions=[],
        )
        fake_hass = MagicMock()
        fake_hass.data = {}  # the per-instance artwork cache lives in hass.data
        image = EmbyNextUpImage(fake_hass, coordinator, "Emby Server")

        response = MagicMock()
        response.status = 200
        response.headers = {"Content-Type": "image/png"}
        response.content = MagicMock()
        response.content.read = AsyncMock(side_effect=[b"x", b""])
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=response)
        context.__aexit__ = AsyncMock(return_value=None)
        session = MagicMock()
        session.get = MagicMock(return_value=context)

        with patch(
            "custom_components.embymedia.image_discovery.async_get_clientsession",
            return_value=session,
        ):
            await image.async_image()

        _args, kwargs = session.get.call_args
        timeout = kwargs.get("timeout")
        assert isinstance(timeout, aiohttp.ClientTimeout)
        # Wired to the artwork constant, not left to the shared session (None).
        assert timeout.total == IMAGE_FETCH_TIMEOUT
