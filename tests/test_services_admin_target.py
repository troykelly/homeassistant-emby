"""Explicit-target and admin-authorization tests for admin services (#341).

restart_server, shutdown_server and run_scheduled_task are HARD BREAKING:
they require an explicit ``config_entry`` target, are registered as Home
Assistant admin-required services, and never fall back to an implicit server.

Every rejection path must raise before any Emby admin call. The zero-call
assertions cover every client's admin methods.
"""

from __future__ import annotations

from collections.abc import Generator
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SSL
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.embymedia.const import CONF_API_KEY, CONF_VERIFY_SSL, DOMAIN
from custom_components.embymedia.exceptions import EmbyConnectionError

from .conftest import setup_mock_emby_client

if TYPE_CHECKING:
    from pytest_homeassistant_custom_component.common import MockUser

ADMIN_METHODS = (
    "async_restart_server",
    "async_shutdown_server",
    "async_run_scheduled_task",
)
TASK_ID = "6330ee8fb4a957f33981f89aa78b030f"


def _entry(host: str, server_id: str) -> MockConfigEntry:
    """Build a config entry for one Emby server."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=f"Emby {host}",
        data={
            CONF_HOST: host,
            CONF_PORT: 8096,
            CONF_SSL: False,
            CONF_API_KEY: f"key-{host}",
            CONF_VERIFY_SSL: True,
        },
        unique_id=server_id,
    )


def _make_client(host: str) -> MagicMock:
    """Build a fully-mocked EmbyClient instance for one host."""
    client = MagicMock(name=f"client-{host}")
    setup_mock_emby_client(client)
    client.async_get_artist_count = AsyncMock(return_value=0)
    client.async_get_boxset_count = AsyncMock(return_value=0)
    client.async_restart_server = AsyncMock()
    client.async_shutdown_server = AsyncMock()
    client.async_run_scheduled_task = AsyncMock()
    return client


@pytest.fixture
def clients() -> Generator[dict[str, MagicMock]]:
    """Yield one mocked client per server host, keyed by host."""
    made: dict[str, MagicMock] = {}

    def _factory(**kwargs: object) -> MagicMock:
        host = str(kwargs["host"])
        if host not in made:
            made[host] = _make_client(host)
        return made[host]

    with (
        patch("custom_components.embymedia.EmbyClient", side_effect=_factory),
        patch(
            "custom_components.embymedia.coordinator.EmbyDataUpdateCoordinator.async_setup_websocket",
            new_callable=AsyncMock,
        ),
    ):
        yield made


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Add and set up one config entry."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _assert_no_admin_calls(clients: dict[str, MagicMock]) -> None:
    """Assert no client received any admin method call."""
    for client in clients.values():
        for method in ADMIN_METHODS:
            getattr(client, method).assert_not_called()


def _admin_data(action: str, config_entry: str | None) -> dict[str, str]:
    """Build call data for an admin action."""
    data: dict[str, str] = {}
    if action == "run_scheduled_task":
        data["task_id"] = TASK_ID
    if config_entry is not None:
        data["config_entry"] = config_entry
    return data


ACTIONS = ("restart_server", "shutdown_server", "run_scheduled_task")
ACTION_METHOD = {
    "restart_server": "async_restart_server",
    "shutdown_server": "async_shutdown_server",
    "run_scheduled_task": "async_run_scheduled_task",
}


@pytest.fixture
def entry_a() -> MockConfigEntry:
    """First Emby server."""
    return _entry("a.local", "server-a")


@pytest.fixture
def entry_b() -> MockConfigEntry:
    """Second Emby server."""
    return _entry("b.local", "server-b")


@pytest.mark.parametrize("action", ACTIONS)
async def test_two_servers_targets_only_selected(
    hass: HomeAssistant,
    clients: dict[str, MagicMock],
    entry_a: MockConfigEntry,
    entry_b: MockConfigEntry,
    action: str,
) -> None:
    """Admin call targeting B awaits B exactly once and never A (matrix 1)."""
    await _setup(hass, entry_a)
    await _setup(hass, entry_b)

    await hass.services.async_call(
        DOMAIN, action, _admin_data(action, entry_b.entry_id), blocking=True
    )

    getattr(clients["b.local"], ACTION_METHOD[action]).assert_awaited_once()
    getattr(clients["a.local"], ACTION_METHOD[action]).assert_not_called()


@pytest.mark.parametrize("action", ACTIONS)
async def test_missing_target_two_entries_zero_calls(
    hass: HomeAssistant,
    clients: dict[str, MagicMock],
    entry_a: MockConfigEntry,
    entry_b: MockConfigEntry,
    action: str,
) -> None:
    """Two entries with no target raises an actionable error, no calls (matrix 2)."""
    await _setup(hass, entry_a)
    await _setup(hass, entry_b)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(DOMAIN, action, _admin_data(action, None), blocking=True)

    message = str(exc_info.value)
    assert entry_a.entry_id in message
    assert entry_b.entry_id in message
    assert "Emby a.local" in message
    assert "Emby b.local" in message
    _assert_no_admin_calls(clients)


@pytest.mark.parametrize("action", ACTIONS)
async def test_missing_target_single_entry_zero_calls(
    hass: HomeAssistant,
    clients: dict[str, MagicMock],
    entry_a: MockConfigEntry,
    action: str,
) -> None:
    """One entry with no target still raises, no implicit fallback (matrix 2)."""
    await _setup(hass, entry_a)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(DOMAIN, action, _admin_data(action, None), blocking=True)

    assert entry_a.entry_id in str(exc_info.value)
    _assert_no_admin_calls(clients)


@pytest.mark.parametrize("action", ACTIONS)
async def test_unknown_entry_id_zero_calls(
    hass: HomeAssistant,
    clients: dict[str, MagicMock],
    entry_a: MockConfigEntry,
    action: str,
) -> None:
    """Unknown config entry ID raises an actionable error, no calls (matrix 3)."""
    await _setup(hass, entry_a)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN, action, _admin_data(action, "not-a-real-entry"), blocking=True
        )

    assert "not-a-real-entry" in str(exc_info.value)
    assert entry_a.entry_id in str(exc_info.value)
    _assert_no_admin_calls(clients)


@pytest.mark.parametrize("action", ACTIONS)
async def test_other_domain_entry_id_zero_calls(
    hass: HomeAssistant,
    clients: dict[str, MagicMock],
    entry_a: MockConfigEntry,
    action: str,
) -> None:
    """A config entry from another domain is rejected, no calls (matrix 3)."""
    await _setup(hass, entry_a)
    other = MockConfigEntry(domain="other_integration", data={}, unique_id="other")
    other.add_to_hass(hass)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN, action, _admin_data(action, other.entry_id), blocking=True
        )

    assert other.entry_id in str(exc_info.value)
    assert entry_a.entry_id in str(exc_info.value)

    _assert_no_admin_calls(clients)


@pytest.mark.parametrize("action", ACTIONS)
async def test_disabled_target_zero_calls(
    hass: HomeAssistant,
    clients: dict[str, MagicMock],
    entry_a: MockConfigEntry,
    entry_b: MockConfigEntry,
    action: str,
) -> None:
    """A disabled target entry raises before any call (matrix 4)."""
    await _setup(hass, entry_a)
    await _setup(hass, entry_b)
    await hass.config_entries.async_set_disabled_by(entry_b.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN, action, _admin_data(action, entry_b.entry_id), blocking=True
        )

    assert "not loaded" in str(exc_info.value).lower()
    _assert_no_admin_calls(clients)


@pytest.mark.parametrize("action", ACTIONS)
async def test_setup_retry_target_zero_calls(
    hass: HomeAssistant,
    clients: dict[str, MagicMock],
    entry_a: MockConfigEntry,
    entry_b: MockConfigEntry,
    action: str,
) -> None:
    """A target in setup-retry state raises before any call (matrix 4)."""
    await _setup(hass, entry_a)
    entry_b.add_to_hass(hass)
    entry_b.mock_state(hass, ConfigEntryState.SETUP_RETRY)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN, action, _admin_data(action, entry_b.entry_id), blocking=True
        )

    assert "not loaded" in str(exc_info.value).lower()
    _assert_no_admin_calls(clients)


@pytest.mark.parametrize("action", ACTIONS)
async def test_unloaded_target_zero_calls(
    hass: HomeAssistant,
    clients: dict[str, MagicMock],
    entry_a: MockConfigEntry,
    entry_b: MockConfigEntry,
    action: str,
) -> None:
    """An unloaded target raises while B is loaded, no calls (matrix 4)."""
    await _setup(hass, entry_a)
    await _setup(hass, entry_b)
    await hass.config_entries.async_unload(entry_b.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN, action, _admin_data(action, entry_b.entry_id), blocking=True
        )

    assert "not loaded" in str(exc_info.value).lower()
    _assert_no_admin_calls(clients)


@pytest.mark.parametrize("action", ACTIONS)
async def test_non_admin_user_unauthorized_zero_calls(
    hass: HomeAssistant,
    clients: dict[str, MagicMock],
    entry_a: MockConfigEntry,
    hass_read_only_user: MockUser,
    action: str,
) -> None:
    """Non-admin user context is rejected by HA admin registration (matrix 5)."""
    await _setup(hass, entry_a)
    context = Context(user_id=hass_read_only_user.id)

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            action,
            _admin_data(action, entry_a.entry_id),
            blocking=True,
            context=context,
        )

    _assert_no_admin_calls(clients)


@pytest.mark.parametrize("action", ACTIONS)
async def test_unknown_user_context_zero_calls(
    hass: HomeAssistant,
    clients: dict[str, MagicMock],
    entry_a: MockConfigEntry,
    action: str,
) -> None:
    """Unknown user context is rejected by HA admin registration (matrix 5)."""
    await _setup(hass, entry_a)
    context = Context(user_id="00000000000000000000000000000000")

    with pytest.raises(UnknownUser):
        await hass.services.async_call(
            DOMAIN,
            action,
            _admin_data(action, entry_a.entry_id),
            blocking=True,
            context=context,
        )

    _assert_no_admin_calls(clients)


@pytest.mark.parametrize("action", ACTIONS)
async def test_system_context_allowed(
    hass: HomeAssistant,
    clients: dict[str, MagicMock],
    entry_a: MockConfigEntry,
    action: str,
) -> None:
    """No user context (automation/system) with a valid target is allowed (matrix 6)."""
    await _setup(hass, entry_a)

    await hass.services.async_call(
        DOMAIN, action, _admin_data(action, entry_a.entry_id), blocking=True
    )

    getattr(clients["a.local"], ACTION_METHOD[action]).assert_awaited_once()


@pytest.mark.parametrize("action", ACTIONS)
async def test_sole_entry_unloaded_service_still_exists(
    hass: HomeAssistant,
    clients: dict[str, MagicMock],
    entry_a: MockConfigEntry,
    action: str,
) -> None:
    """Sole entry unloaded: service exists and returns actionable error (matrix 7)."""
    await _setup(hass, entry_a)
    await hass.config_entries.async_unload(entry_a.entry_id)
    await hass.async_block_till_done()

    assert hass.services.has_service(DOMAIN, action)
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN, action, _admin_data(action, entry_a.entry_id), blocking=True
        )

    assert entry_a.entry_id in str(exc_info.value)
    assert "not loaded" in str(exc_info.value).lower()
    _assert_no_admin_calls(clients)


@pytest.mark.parametrize("action", ACTIONS)
async def test_target_b_connection_error_surfaces_a_never_called(
    hass: HomeAssistant,
    clients: dict[str, MagicMock],
    entry_a: MockConfigEntry,
    entry_b: MockConfigEntry,
    action: str,
) -> None:
    """B raising a connection error surfaces, A never called (matrix 8)."""
    await _setup(hass, entry_a)
    await _setup(hass, entry_b)
    getattr(clients["b.local"], ACTION_METHOD[action]).side_effect = EmbyConnectionError("down")

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN, action, _admin_data(action, entry_b.entry_id), blocking=True
        )

    assert "connection error" in str(exc_info.value).lower()
    getattr(clients["b.local"], ACTION_METHOD[action]).assert_awaited_once()
    getattr(clients["a.local"], ACTION_METHOD[action]).assert_not_called()
