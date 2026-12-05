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
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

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
