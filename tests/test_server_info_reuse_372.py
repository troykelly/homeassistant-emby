"""Regression tests for issue #372: one authenticated /System/Info GET per setup attempt.

Acceptance criteria covered:
1. A successful entry setup issues exactly one authenticated /System/Info GET for setup and
   the first server refresh together (previously three). A config-flow validation step issues
   one GET (previously two). A scheduled refresh after setup fetches fresh data (a second GET).
2. Wrong credentials still fail validation, a host change validates against the new host, and
   the transient metadata handed to the first refresh is released after a failed setup and on
   unload.

A counting fake server stands in for the aiohttp transport. It records every request by host
and path, so the tests observe the wire-level GET count of /System/Info.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractContextManager, asynccontextmanager
from time import perf_counter
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SSL
from homeassistant.data_entry_flow import FlowResult, FlowResultType
from homeassistant.exceptions import ConfigEntryNotReady

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import (
    CONF_API_KEY,
    CONF_ENABLE_DISCOVERY_SENSORS,
    CONF_ENABLE_WEBSOCKET,
    CONF_VERIFY_SSL,
    DOMAIN,
)
from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator
from custom_components.embymedia.coordinator_sensors import EmbyServerCoordinator
from custom_components.embymedia.exceptions import EmbyAuthenticationError
from tests.conftest import add_coordinator_mocks
from tests.ha_test_support import MockConfigEntry

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

PRIMARY_HOST = "emby.local"
SECONDARY_HOST = "new-emby.local"
PORT = 8096
SYSTEM_INFO_PATH = "/System/Info"
PRIMARY_INFO: dict[str, object] = {
    "Id": "server-primary",
    "ServerName": "Primary Emby",
    "Version": "4.9.2.0",
    "HasPendingRestart": False,
    "HasUpdateAvailable": False,
}
SECONDARY_INFO: dict[str, object] = {
    "Id": "server-secondary",
    "ServerName": "Secondary Emby",
    "Version": "4.9.2.0",
    "HasPendingRestart": False,
    "HasUpdateAvailable": False,
}


class _FakeResponse:
    """Minimal response with the attributes EmbyClient._request reads."""

    def __init__(self, status: int, payload: object) -> None:
        self.status = status
        self.reason = "OK" if status < 400 else "Error"
        self._payload = payload

    def raise_for_status(self) -> None:
        """Raise for error statuses like aiohttp does."""
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")

    async def json(self) -> object:
        """Return the canned JSON payload."""
        return self._payload


class CountingEmbyServer:
    """Counting fake Emby servers keyed by host.

    Each host serves /System/Info with its own payload and status. Every request is recorded
    as (method, host, path) so tests can count authenticated /System/Info GETs exactly.
    """

    def __init__(self) -> None:
        self._info: dict[str, tuple[int, dict[str, object]]] = {}
        self.requests: list[tuple[str, str, str]] = []

    def add_host(self, host: str, info: dict[str, object], *, status: int = 200) -> None:
        """Register a host with its /System/Info payload and response status."""
        self._info[host] = (status, info)

    def info_gets(self) -> list[str]:
        """Return the host of every GET to /System/Info, in request order."""
        return [
            host
            for method, host, path in self.requests
            if method == "GET" and path == SYSTEM_INFO_PATH
        ]

    @asynccontextmanager
    async def request(
        self,
        method: str,
        url: str,
        **_kwargs: Any,
    ) -> AsyncIterator[_FakeResponse]:
        """Serve one request from the fake server registry."""
        from urllib.parse import urlsplit

        parts = urlsplit(url)
        host = parts.hostname or ""
        path = parts.path
        self.requests.append((method.upper(), host, path))
        if path == SYSTEM_INFO_PATH and host in self._info:
            status, info = self._info[host]
            yield _FakeResponse(status, info)
            return
        if path == "/Sessions":
            yield _FakeResponse(200, [])
            return
        if path == "/Users":
            yield _FakeResponse(200, [])
            return
        yield _FakeResponse(200, {})


def _install_fake_server(server: CountingEmbyServer) -> AbstractContextManager[object]:
    """Patch aiohttp session creation so EmbyClient talks to the counting fake."""
    session = MagicMock()
    session.closed = False
    session.close = AsyncMock()
    session.request = server.request
    return patch(
        "custom_components.embymedia.api.EmbyClient._get_session", AsyncMock(return_value=session)
    )


def _entry(host: str = PRIMARY_HOST) -> MockConfigEntry:
    """Build an Emby config entry with websocket and discovery disabled for deterministic counts."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Issue 372 Emby",
        data={
            CONF_HOST: host,
            CONF_PORT: PORT,
            CONF_SSL: False,
            CONF_API_KEY: "test-key",
            CONF_VERIFY_SSL: True,
        },
        options={
            CONF_ENABLE_WEBSOCKET: False,
            CONF_ENABLE_DISCOVERY_SENSORS: False,
        },
        unique_id=str(PRIMARY_INFO["Id"]),
        version=1,
    )


async def _submit_user_step(
    hass: HomeAssistant, host: str, api_key: str = "test-key"
) -> FlowResult:
    """Run the config-flow user step against one host and return the flow result."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: host,
            CONF_PORT: PORT,
            CONF_SSL: False,
            CONF_API_KEY: api_key,
            CONF_VERIFY_SSL: True,
        },
    )


def _capture_server_coordinators() -> tuple[
    list[EmbyServerCoordinator], Callable[..., EmbyServerCoordinator]
]:
    """Return a list recording each server coordinator, and a factory that builds real ones."""
    captured: list[EmbyServerCoordinator] = []

    def _factory(*args: object, **kwargs: object) -> EmbyServerCoordinator:
        coordinator = EmbyServerCoordinator(*args, **kwargs)  # type: ignore[arg-type]
        captured.append(coordinator)
        return coordinator

    return captured, _factory


class StartupEmbyServer(CountingEmbyServer):
    """Track HTTP concurrency and timing with no sockets or live credentials."""

    def __init__(self, *, denied: bool = False) -> None:
        super().__init__()
        self.add_host(PRIMARY_HOST, PRIMARY_INFO, status=401 if denied else 200)
        self.active: set[str] = set()
        self.completed: set[str] = set()
        self.peak = 0
        self.overlap: dict[str, set[str]] = {}
        self.first_request: float | None = None
        self.last_response = 0.0

    @asynccontextmanager
    async def request(
        self, method: str, url: str, **kwargs: object
    ) -> AsyncIterator[_FakeResponse]:
        from urllib.parse import urlsplit

        path = urlsplit(url).path
        if self.first_request is None:
            self.first_request = perf_counter()
        self.overlap.setdefault(path, set()).update(self.active)
        self.active.add(path)
        self.peak = max(self.peak, len(self.active))
        try:
            await asyncio.sleep(0.020)
            if path == "/LiveTv/Info":
                self.requests.append((method, PRIMARY_HOST, path))
                yield _FakeResponse(200, {"IsEnabled": True, "EnabledUsers": ["tv-user"]})
            elif path.startswith("/LiveTv/"):
                self.requests.append((method, PRIMARY_HOST, path))
                assert "/LiveTv/Info" in self.completed
                if path.endswith("/Timers"):
                    yield _FakeResponse(503, {})
                else:
                    yield _FakeResponse(200, {"TotalRecordCount": 4, "Items": [{"Id": "one"}]})
            elif path == "/Users":
                self.requests.append((method, PRIMARY_HOST, path))
                yield _FakeResponse(403, {})
            else:
                async with super().request(method, url, **kwargs) as response:
                    yield response
        finally:
            self.last_response = perf_counter()
            self.active.remove(path)
            self.completed.add(path)


@pytest.mark.parametrize("denied", [False, True])
async def test_setup_requests_overlap_after_identity_validation(
    hass: HomeAssistant, denied: bool
) -> None:
    """Measure setup with an optional profile and a timer failure, preserving other data."""
    entry = _entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={CONF_ENABLE_WEBSOCKET: False})
    server = StartupEmbyServer(denied=denied)
    with _install_fake_server(server):
        start = perf_counter()
        loaded = await hass.config_entries.async_setup(entry.entry_id)
        elapsed = perf_counter() - start
        paths = Counter(path for _, _, path in server.requests)
        assert server.first_request is not None
        request_span = server.last_response - server.first_request
        print(
            f"startup: {elapsed * 1000:.1f} ms; request span {request_span * 1000:.1f} ms; "
            f"{sum(paths.values())} requests; peak {server.peak}"
        )

        assert not server.active
        assert paths[SYSTEM_INFO_PATH] == 1
        assert all(SYSTEM_INFO_PATH not in active for active in server.overlap.values())
        if denied:
            assert not loaded
            assert paths == {SYSTEM_INFO_PATH: 1}
            return

        assert loaded
        assert paths["/Library/VirtualFolders"] == 0
        assert paths["/Users"] == 1
        independent = {"/Users", "/Sessions", "/Artists", "/LiveTv/Info"}
        for path in independent:
            overlaps = server.overlap[path] | {
                other for other, active in server.overlap.items() if path in active
            }
            assert independent - {path} <= overlaps
        assert {"/LiveTv/Timers", "/LiveTv/SeriesTimers"} <= server.overlap["/LiveTv/Recordings"]
        assert server.peak == 8
        assert not entry.runtime_data.discovery_coordinators
        assert entry.runtime_data.server_coordinator.data["recording_count"] == 4
        assert entry.runtime_data.server_coordinator.data["scheduled_timer_count"] == 0
        assert entry.runtime_data.server_coordinator.data["series_timer_count"] == 1
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("cancel", [False, True])
async def test_startup_joins_http_requests_before_cleanup(
    hass: HomeAssistant, cancel: bool
) -> None:
    """A required refresh failure or caller cancellation settles all siblings."""
    from urllib.parse import urlsplit

    release = asyncio.Event()
    started = asyncio.Event()
    active: set[str] = set()
    cancelled: set[str] = set()

    class BlockingServer(CountingEmbyServer):
        @asynccontextmanager
        async def request(
            self, method: str, url: str, **kwargs: object
        ) -> AsyncIterator[_FakeResponse]:
            path = urlsplit(url).path
            if path == SYSTEM_INFO_PATH:
                async with super().request(method, url, **kwargs) as response:
                    yield response
                return
            active.add(path)
            if {"/Users", "/Sessions", "/ScheduledTasks", "/Artists"} <= active:
                started.set()
            try:
                if path == "/Sessions" and not cancel:
                    await started.wait()
                    yield _FakeResponse(503, {})
                else:
                    await release.wait()
                    pytest.fail(f"Request was not cancelled: {path}")
            except asyncio.CancelledError:
                cancelled.add(path)
                raise
            finally:
                active.remove(path)

    server = BlockingServer()
    server.add_host(PRIMARY_HOST, PRIMARY_INFO)
    entry = _entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={CONF_ENABLE_WEBSOCKET: False})
    captured, factory = _capture_server_coordinators()
    with (
        _install_fake_server(server),
        patch("custom_components.embymedia.EmbyServerCoordinator", side_effect=factory),
    ):
        setup = asyncio.create_task(hass.config_entries.async_setup(entry.entry_id))
        try:
            await asyncio.wait_for(started.wait(), 2)
            if cancel:
                setup.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(setup, 2)
            else:
                assert not await asyncio.wait_for(setup, 2)
                assert entry.state is ConfigEntryState.SETUP_RETRY
            assert {"/Users", "/ScheduledTasks", "/Artists"} <= cancelled
            assert not active
            assert captured and not captured[0].has_pending_server_info
            assert not getattr(entry, "runtime_data", None)
        finally:
            setup.cancel()
            release.set()
            await asyncio.gather(setup, return_exceptions=True)


class TestSetupIssuesOneInfoFetch:
    """Acceptance (1): setup and first refresh share one authenticated /System/Info GET."""

    @pytest.mark.asyncio
    async def test_successful_setup_issues_exactly_one_info_get(self, hass: HomeAssistant) -> None:
        """Setup plus the first server refresh issue one /System/Info GET (was three)."""
        server = CountingEmbyServer()
        server.add_host(PRIMARY_HOST, PRIMARY_INFO)
        entry = _entry()
        entry.add_to_hass(hass)

        with (
            _install_fake_server(server),
            patch(
                "custom_components.embymedia.coordinator.EmbyDataUpdateCoordinator.async_setup_websocket",
                new_callable=AsyncMock,
            ),
        ):
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        assert server.info_gets() == [PRIMARY_HOST]

    @pytest.mark.asyncio
    async def test_scheduled_refresh_after_setup_fetches_fresh_info(
        self, hass: HomeAssistant
    ) -> None:
        """The handed-off metadata serves the first refresh only; the next refresh is a new GET."""
        server = CountingEmbyServer()
        server.add_host(PRIMARY_HOST, PRIMARY_INFO)
        entry = _entry()
        entry.add_to_hass(hass)

        with (
            _install_fake_server(server),
            patch(
                "custom_components.embymedia.coordinator.EmbyDataUpdateCoordinator.async_setup_websocket",
                new_callable=AsyncMock,
            ),
        ):
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
            assert len(server.info_gets()) == 1

            await entry.runtime_data.server_coordinator.async_refresh()
            await hass.async_block_till_done()

        assert len(server.info_gets()) == 2

    @pytest.mark.asyncio
    async def test_transient_info_is_released_after_failed_setup(self, hass: HomeAssistant) -> None:
        """A setup that fails at the first refresh releases the handed-off metadata."""
        server = CountingEmbyServer()
        server.add_host(PRIMARY_HOST, PRIMARY_INFO)
        entry = _entry()
        entry.add_to_hass(hass)
        captured, factory = _capture_server_coordinators()

        with (
            _install_fake_server(server),
            patch("custom_components.embymedia.EmbyServerCoordinator", side_effect=factory),
            patch.object(
                EmbyDataUpdateCoordinator,
                "async_config_entry_first_refresh",
                AsyncMock(side_effect=ConfigEntryNotReady("first refresh failed")),
            ),
        ):
            assert not await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert captured
        assert captured[0].has_pending_server_info is False

    @pytest.mark.asyncio
    async def test_transient_info_is_released_on_unload(self, hass: HomeAssistant) -> None:
        """Unload releases a seed that no refresh has consumed yet.

        The entry is set up normally, then a fresh unconsumed seed is handed to its
        server coordinator. Unload must drop that seed, so the coordinator reports no
        pending metadata after the entry is no longer loaded.
        """
        server = CountingEmbyServer()
        server.add_host(PRIMARY_HOST, PRIMARY_INFO)
        entry = _entry()
        entry.add_to_hass(hass)
        captured, factory = _capture_server_coordinators()

        with (
            _install_fake_server(server),
            patch("custom_components.embymedia.EmbyServerCoordinator", side_effect=factory),
            patch(
                "custom_components.embymedia.coordinator.EmbyDataUpdateCoordinator.async_setup_websocket",
                new_callable=AsyncMock,
            ),
        ):
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
            assert captured
            server_coordinator = captured[0]
            server_coordinator.seed_server_info(PRIMARY_INFO)  # type: ignore[arg-type]
            assert server_coordinator.has_pending_server_info is True
            assert await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.NOT_LOADED
        assert server_coordinator.has_pending_server_info is False


class TestConfigFlowIssuesOneInfoFetch:
    """Acceptance (1) and (2): one validation GET; wrong creds and host changes stay correct."""

    @pytest.mark.asyncio
    async def test_validation_step_issues_one_info_get(self, hass: HomeAssistant) -> None:
        """The config-flow validation step fetches /System/Info once (was two)."""
        server = CountingEmbyServer()
        server.add_host(PRIMARY_HOST, PRIMARY_INFO)

        with _install_fake_server(server):
            result = await _submit_user_step(hass, PRIMARY_HOST)

        assert result["type"] is FlowResultType.FORM
        assert not result.get("errors")
        assert server.info_gets() == [PRIMARY_HOST]

    @pytest.mark.asyncio
    async def test_wrong_credentials_still_fail_validation(self, hass: HomeAssistant) -> None:
        """A 401 from /System/Info still maps to invalid_auth."""
        server = CountingEmbyServer()
        server.add_host(PRIMARY_HOST, PRIMARY_INFO, status=401)

        with _install_fake_server(server):
            result = await _submit_user_step(hass, PRIMARY_HOST, api_key="wrong-key")

        assert result["type"] is FlowResultType.FORM
        assert result["errors"]["base"] == "invalid_auth"
        assert server.info_gets() == [PRIMARY_HOST]

    @pytest.mark.asyncio
    async def test_host_change_validates_against_new_host(self, hass: HomeAssistant) -> None:
        """A new host is validated against its own server, never the previously validated one."""
        server = CountingEmbyServer()
        server.add_host(PRIMARY_HOST, PRIMARY_INFO)
        server.add_host(SECONDARY_HOST, SECONDARY_INFO)

        with _install_fake_server(server):
            await _submit_user_step(hass, PRIMARY_HOST)
            await _submit_user_step(hass, SECONDARY_HOST)

        assert server.info_gets() == [PRIMARY_HOST, SECONDARY_HOST]


class TestClientTransientInfoHandoff:
    """Unit contract for the client's per-attempt metadata handoff."""

    @pytest.mark.asyncio
    async def test_validate_then_get_server_info_issues_one_get(self) -> None:
        """Validating then identifying the server costs one authenticated GET."""
        server = CountingEmbyServer()
        server.add_host(PRIMARY_HOST, PRIMARY_INFO)
        client = EmbyClient(host=PRIMARY_HOST, port=PORT, api_key="test-key")

        with _install_fake_server(server):
            assert await client.async_validate_connection() is True
            info = await client.async_get_server_info()

        assert info["Id"] == PRIMARY_INFO["Id"]
        assert server.info_gets() == [PRIMARY_HOST]

    @pytest.mark.asyncio
    async def test_handoff_is_consumed_once_then_next_call_fetches(self) -> None:
        """A second server-info call after the handoff is consumed performs a fresh GET."""
        server = CountingEmbyServer()
        server.add_host(PRIMARY_HOST, PRIMARY_INFO)
        client = EmbyClient(host=PRIMARY_HOST, port=PORT, api_key="test-key")

        with _install_fake_server(server):
            await client.async_validate_connection()
            await client.async_get_server_info()
            await client.async_get_server_info()

        assert server.info_gets() == [PRIMARY_HOST, PRIMARY_HOST]

    @pytest.mark.asyncio
    async def test_failed_validation_leaves_no_handoff(self) -> None:
        """A rejected validation stores nothing, so no stale metadata survives a failure."""
        server = CountingEmbyServer()
        server.add_host(PRIMARY_HOST, PRIMARY_INFO, status=401)
        client = EmbyClient(host=PRIMARY_HOST, port=PORT, api_key="wrong-key")

        with (
            _install_fake_server(server),
            pytest.raises(EmbyAuthenticationError),
        ):
            await client.async_validate_connection()

        assert client._transient_info is None

    @pytest.mark.asyncio
    async def test_failed_validation_clears_prior_handoff(self) -> None:
        """A rejected validation drops the payload a previous successful one stored.

        The public validation method must never leave an earlier payload behind:
        after a 401 the handoff is empty, so the next server-info call performs a fresh GET.
        """
        server = CountingEmbyServer()
        server.add_host(PRIMARY_HOST, PRIMARY_INFO)
        client = EmbyClient(host=PRIMARY_HOST, port=PORT, api_key="test-key")

        with _install_fake_server(server):
            await client.async_validate_connection()
            server.add_host(PRIMARY_HOST, PRIMARY_INFO, status=401)
            with pytest.raises(EmbyAuthenticationError):
                await client.async_validate_connection()

        assert client._transient_info is None

    @pytest.mark.asyncio
    async def test_close_releases_unconsumed_handoff(self) -> None:
        """Closing the client drops any validated-but-unconsumed metadata."""
        server = CountingEmbyServer()
        server.add_host(PRIMARY_HOST, PRIMARY_INFO)
        client = EmbyClient(host=PRIMARY_HOST, port=PORT, api_key="test-key")

        with _install_fake_server(server):
            await client.async_validate_connection()
            await client.close()

        assert client._transient_info is None


class TestServerCoordinatorHandoff:
    """Unit contract for the per-attempt metadata handoff on the server coordinator."""

    @staticmethod
    def _coordinator(hass: HomeAssistant, client: MagicMock) -> EmbyServerCoordinator:
        entry = _entry()
        entry.add_to_hass(hass)
        return EmbyServerCoordinator(
            hass=hass,
            client=client,
            server_id="server-primary",
            server_name="Primary Emby",
            config_entry=entry,
            scan_interval=60,
        )

    @pytest.mark.asyncio
    async def test_seeded_info_is_consumed_once_by_first_refresh(self, hass: HomeAssistant) -> None:
        """The first refresh uses seeded info without a GET; the next refresh fetches."""
        client = MagicMock()
        add_coordinator_mocks(client)
        client.async_get_server_info = AsyncMock(return_value=PRIMARY_INFO)
        coordinator = self._coordinator(hass, client)

        coordinator.seed_server_info(PRIMARY_INFO)  # type: ignore[arg-type]
        assert coordinator.has_pending_server_info is True
        await coordinator._async_update_data()
        assert client.async_get_server_info.await_count == 0
        assert coordinator.has_pending_server_info is False

        await coordinator._async_update_data()
        assert client.async_get_server_info.await_count == 1

    @pytest.mark.asyncio
    async def test_release_discards_seeded_info_without_a_fetch(self, hass: HomeAssistant) -> None:
        """Releasing the handoff drops it, so the next refresh fetches fresh data."""
        client = MagicMock()
        add_coordinator_mocks(client)
        client.async_get_server_info = AsyncMock(return_value=PRIMARY_INFO)
        coordinator = self._coordinator(hass, client)

        coordinator.seed_server_info(PRIMARY_INFO)  # type: ignore[arg-type]
        coordinator.release_server_info()
        assert coordinator.has_pending_server_info is False

        await coordinator._async_update_data()
        assert client.async_get_server_info.await_count == 1
