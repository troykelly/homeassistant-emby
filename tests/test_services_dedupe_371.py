"""Tests for issue #371: deduplicated multi-target work and bounded dispatch.

Covers:
- the same player supplied as both entity and device sends exactly one command;
- a server-wide action over players on two servers executes once per server;
- distinct session commands all still execute;
- a hundred targets never exceed the concurrency limit (peak in-flight calls);
- an unknown target fails fast with no commands sent.

CONCURRENCY_LIMIT mirrors services.MAX_CONCURRENT_SERVICE_CALLS. It is a literal
here so the red run fails on behaviour rather than on an import error.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.const import (
    ATTR_DEVICE_ID,
    ATTR_ENTITY_ID,
    CONF_HOST,
    CONF_PORT,
    CONF_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.embymedia.const import (
    CONF_API_KEY,
    CONF_PREFIX_MEDIA_PLAYER,
    CONF_VERIFY_SSL,
    DOMAIN,
)
from custom_components.embymedia.services import (
    ATTR_COMMAND,
    ATTR_ITEM_ID,
    ATTR_LIBRARY_ID,
    ATTR_TIMER_ID,
    ATTR_USER_ID,
    SERVICE_CANCEL_RECORDING,
    SERVICE_MARK_PLAYED,
    SERVICE_REFRESH_LIBRARY,
    SERVICE_SEND_COMMAND,
    _execute_parallel,
)

from .conftest import add_coordinator_mocks

# Mirrors services.MAX_CONCURRENT_SERVICE_CALLS (see module docstring).
CONCURRENCY_LIMIT = 8

WEBSOCKET_PATCH = (
    "custom_components.embymedia.coordinator.EmbyDataUpdateCoordinator.async_setup_websocket"
)


def _session(session_id: str, device_id: str, name: str) -> dict[str, object]:
    """Build a minimal remote-controllable Emby session payload."""
    return {
        "Id": session_id,
        "DeviceId": device_id,
        "DeviceName": name,
        "Client": "Test Client",
        "UserName": "TestUser",
        "UserId": "user-123",
        "PlayableMediaTypes": ["Audio", "Video"],
        "SupportsRemoteControl": True,
    }


async def _setup_server(
    hass: HomeAssistant,
    server_id: str,
    sessions: list[dict[str, object]],
) -> tuple[MockConfigEntry, MagicMock]:
    """Set up one Emby config entry backed by its own fake client."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: f"{server_id}.local",
            CONF_PORT: 8096,
            CONF_SSL: False,
            CONF_API_KEY: f"key-{server_id}",
            CONF_VERIFY_SSL: True,
        },
        options={CONF_PREFIX_MEDIA_PLAYER: False},
        unique_id=server_id,
    )
    entry.add_to_hass(hass)

    with patch("custom_components.embymedia.EmbyClient", autospec=True) as mock_client_class:
        client = mock_client_class.return_value
        client.async_validate_connection = AsyncMock(return_value=True)
        client.async_get_server_info = AsyncMock(
            return_value={"Id": server_id, "ServerName": server_id, "Version": "4.9.2.0"}
        )
        client.async_get_sessions = AsyncMock(return_value=sessions)
        client.async_send_general_command = AsyncMock()
        client.async_refresh_library = AsyncMock()
        client.async_cancel_timer = AsyncMock()
        client.async_mark_played = AsyncMock()
        client.close = AsyncMock()
        add_coordinator_mocks(client)

        with patch(WEBSOCKET_PATCH, new_callable=AsyncMock):
            await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

    return entry, client


def _media_players(hass: HomeAssistant, entry: MockConfigEntry) -> list[str]:
    """Return the sorted media_player entity IDs owned by a config entry."""
    entity_reg = er.async_get(hass)
    entities = er.async_entries_for_config_entry(entity_reg, entry.entry_id)
    return sorted(e.entity_id for e in entities if e.domain == "media_player")


def _device_for(hass: HomeAssistant, entity_id: str) -> str:
    """Return the device ID that owns an entity."""
    entry = er.async_get(hass).async_get(entity_id)
    assert entry is not None
    assert entry.device_id is not None
    return str(entry.device_id)


class _Gauge:
    """Records calls and the peak number of calls in flight at once."""

    def __init__(self) -> None:
        self.in_flight = 0
        self.peak = 0
        self.calls: list[str] = []

    @contextmanager
    def track(self, label: str) -> Iterator[None]:
        """Track one call as in flight for the duration of the block."""
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        self.calls.append(label)
        try:
            yield
        finally:
            self.in_flight -= 1


class TestSameTargetDeduplication:
    """Acceptance (1): the same player as entity and device sends one command."""

    @pytest.mark.asyncio
    async def test_entity_and_device_for_same_player_sends_one_command(
        self, hass: HomeAssistant
    ) -> None:
        """Supplying one player as entity_id and device_id sends a single command."""
        entry, client = await _setup_server(
            hass,
            "server-a",
            [_session("session-1", "device-1", "Player One")],
        )
        (entity_id,) = _media_players(hass, entry)
        device_id = _device_for(hass, entity_id)

        await hass.services.async_call(
            DOMAIN,
            SERVICE_SEND_COMMAND,
            {
                ATTR_ENTITY_ID: [entity_id],
                ATTR_DEVICE_ID: [device_id],
                ATTR_COMMAND: "DisplayContent",
            },
            blocking=True,
        )

        assert client.async_send_general_command.await_count == 1

    @pytest.mark.asyncio
    async def test_repeated_entity_sends_one_command(self, hass: HomeAssistant) -> None:
        """Repeating the same entity_id in one call sends a single command."""
        entry, client = await _setup_server(
            hass,
            "server-a",
            [_session("session-1", "device-1", "Player One")],
        )
        (entity_id,) = _media_players(hass, entry)

        await hass.services.async_call(
            DOMAIN,
            SERVICE_SEND_COMMAND,
            {ATTR_ENTITY_ID: [entity_id, entity_id], ATTR_COMMAND: "DisplayContent"},
            blocking=True,
        )

        assert client.async_send_general_command.await_count == 1

    @pytest.mark.asyncio
    async def test_timer_action_over_two_players_on_one_server_runs_once(
        self, hass: HomeAssistant
    ) -> None:
        """A timer action over two players on one server runs once for that server."""
        entry, client = await _setup_server(
            hass,
            "server-a",
            [
                _session("session-1", "device-1", "Player One"),
                _session("session-2", "device-2", "Player Two"),
            ],
        )
        entity_ids = _media_players(hass, entry)

        await hass.services.async_call(
            DOMAIN,
            SERVICE_CANCEL_RECORDING,
            {ATTR_ENTITY_ID: entity_ids, ATTR_TIMER_ID: "timer-1"},
            blocking=True,
        )

        client.async_cancel_timer.assert_awaited_once_with(timer_id="timer-1")

    @pytest.mark.asyncio
    async def test_item_action_over_two_players_on_one_server_runs_once(
        self, hass: HomeAssistant
    ) -> None:
        """mark_played over two players on one server, same user, runs once."""
        entry, client = await _setup_server(
            hass,
            "server-a",
            [
                _session("session-1", "device-1", "Player One"),
                _session("session-2", "device-2", "Player Two"),
            ],
        )
        entity_ids = _media_players(hass, entry)

        await hass.services.async_call(
            DOMAIN,
            SERVICE_MARK_PLAYED,
            {
                ATTR_ENTITY_ID: entity_ids,
                ATTR_ITEM_ID: "item-1",
                ATTR_USER_ID: "user-1",
            },
            blocking=True,
        )

        client.async_mark_played.assert_awaited_once_with(user_id="user-1", item_id="item-1")


class TestServerWideDeduplication:
    """Acceptance (1): a server-wide action runs once on each intended server."""

    @pytest.mark.asyncio
    async def test_server_wide_refresh_runs_once_per_server(self, hass: HomeAssistant) -> None:
        """Players on servers A (two) and B (one) refresh each server exactly once."""
        entry_a, client_a = await _setup_server(
            hass,
            "server-a",
            [
                _session("session-a1", "device-a1", "Alpha One"),
                _session("session-a2", "device-a2", "Alpha Two"),
            ],
        )
        entry_b, client_b = await _setup_server(
            hass,
            "server-b",
            [_session("session-b1", "device-b1", "Beta One")],
        )
        entity_ids = _media_players(hass, entry_a) + _media_players(hass, entry_b)
        assert len(entity_ids) == 3

        await hass.services.async_call(
            DOMAIN,
            SERVICE_REFRESH_LIBRARY,
            {ATTR_ENTITY_ID: entity_ids, ATTR_LIBRARY_ID: "library-1"},
            blocking=True,
        )

        client_a.async_refresh_library.assert_awaited_once_with(library_id="library-1")
        client_b.async_refresh_library.assert_awaited_once_with(library_id="library-1")


class TestDistinctSessionCommands:
    """Acceptance (1): distinct session commands all still execute."""

    @pytest.mark.asyncio
    async def test_distinct_players_each_receive_command(self, hass: HomeAssistant) -> None:
        """Three distinct players on one server each receive the command once."""
        entry, client = await _setup_server(
            hass,
            "server-a",
            [
                _session("session-1", "device-1", "Player One"),
                _session("session-2", "device-2", "Player Two"),
                _session("session-3", "device-3", "Player Three"),
            ],
        )
        entity_ids = _media_players(hass, entry)
        assert len(entity_ids) == 3

        await hass.services.async_call(
            DOMAIN,
            SERVICE_SEND_COMMAND,
            {ATTR_ENTITY_ID: entity_ids, ATTR_COMMAND: "DisplayContent"},
            blocking=True,
        )

        sent_sessions = sorted(
            call.kwargs["session_id"] for call in client.async_send_general_command.await_args_list
        )
        assert sent_sessions == ["session-1", "session-2", "session-3"]


class TestBoundedDispatch:
    """Acceptance (2): hundreds of targets never exceed the concurrency limit."""

    @pytest.mark.asyncio
    async def test_hundred_targets_never_exceed_concurrency_limit(
        self, hass: HomeAssistant
    ) -> None:
        """A hundred session commands run with at most CONCURRENCY_LIMIT in flight."""
        sessions = [_session(f"session-{i}", f"device-{i}", f"Player {i:03d}") for i in range(100)]
        entry, client = await _setup_server(hass, "server-a", sessions)
        entity_ids = _media_players(hass, entry)
        assert len(entity_ids) == 100

        gauge = _Gauge()

        async def slow_command(session_id: str, command: str) -> None:
            with gauge.track(session_id):
                await asyncio.sleep(0.001)

        client.async_send_general_command = AsyncMock(side_effect=slow_command)

        await hass.services.async_call(
            DOMAIN,
            SERVICE_SEND_COMMAND,
            {ATTR_ENTITY_ID: entity_ids, ATTR_COMMAND: "DisplayContent"},
            blocking=True,
        )

        assert client.async_send_general_command.await_count == 100
        assert len(set(gauge.calls)) == 100
        assert gauge.peak <= CONCURRENCY_LIMIT
        assert gauge.peak > 1


class TestFailFastValidation:
    """Acceptance (2): unknown targets still fail fast with no commands sent."""

    @pytest.mark.asyncio
    async def test_unknown_entity_fails_fast_without_sending(self, hass: HomeAssistant) -> None:
        """A valid target plus an unknown one raises before any command is sent."""
        entry, client = await _setup_server(
            hass,
            "server-a",
            [_session("session-1", "device-1", "Player One")],
        )
        (entity_id,) = _media_players(hass, entry)

        with pytest.raises(HomeAssistantError, match="not found"):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SEND_COMMAND,
                {
                    ATTR_ENTITY_ID: [entity_id, "media_player.does_not_exist"],
                    ATTR_COMMAND: "DisplayContent",
                },
                blocking=True,
            )

        client.async_send_general_command.assert_not_awaited()


class TestExecuteParallelBounds:
    """Direct checks on the bounded executor (#371)."""

    @pytest.mark.asyncio
    async def test_three_hundred_operations_bound_tasks_and_in_flight(self) -> None:
        """300 operations run on at most CONCURRENCY_LIMIT worker tasks, in flight."""
        gauge = _Gauge()
        worker_tasks: set[asyncio.Task[object]] = set()

        async def operation(index: int) -> None:
            current = asyncio.current_task()
            assert current is not None
            worker_tasks.add(current)
            with gauge.track(str(index)):
                await asyncio.sleep(0)

        operations: list[Callable[[], Awaitable[None]]] = [
            (lambda i=i: operation(i)) for i in range(300)
        ]
        await _execute_parallel(operations)

        assert len(gauge.calls) == 300
        assert gauge.peak <= CONCURRENCY_LIMIT
        assert len(worker_tasks) <= CONCURRENCY_LIMIT

    @pytest.mark.asyncio
    async def test_failure_does_not_stop_siblings_and_first_by_order_is_raised(self) -> None:
        """Every operation runs; the first failure in target order is raised."""
        ran: list[int] = []

        async def operation(index: int) -> None:
            ran.append(index)
            await asyncio.sleep(0)
            if index in (3, 7):
                raise HomeAssistantError(f"failed {index}")

        operations: list[Callable[[], Awaitable[None]]] = [
            (lambda i=i: operation(i)) for i in range(20)
        ]
        with pytest.raises(HomeAssistantError, match="failed 3"):
            await _execute_parallel(operations)

        assert sorted(ran) == list(range(20))

    @pytest.mark.asyncio
    async def test_cancellation_stops_unstarted_operations(self) -> None:
        """Cancelling the caller cancels in-flight work and starts no new work."""
        started: list[int] = []

        async def operation(index: int) -> None:
            started.append(index)
            await asyncio.sleep(10)

        operations: list[Callable[[], Awaitable[None]]] = [
            (lambda i=i: operation(i)) for i in range(50)
        ]
        task = asyncio.ensure_future(_execute_parallel(operations))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert len(started) == CONCURRENCY_LIMIT
