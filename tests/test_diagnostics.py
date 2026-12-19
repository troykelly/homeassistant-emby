"""Test privacy-safe diagnostics using synthetic runtime snapshots (#586)."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from homeassistant.core import HomeAssistant

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.artwork_policy import store_artwork_policies
from custom_components.embymedia.const import DOMAIN, EmbyRuntimeData
from custom_components.embymedia.diagnostics import (
    async_get_config_entry_diagnostics,
    async_get_device_diagnostics,
)

SERVER = "private-server-id"
DEVICE = "private-device-id"
PRIVATE = "private-content"


@pytest.fixture
def snapshot() -> SimpleNamespace:
    """Use a real client's in-memory metrics/cache and synthetic coordinator data."""
    client = EmbyClient("private-host.local", 8096, "private-api-key", ssl=True)
    session = SimpleNamespace(
        device_id=DEVICE,
        device_name=PRIVATE,
        client_name=PRIVATE,
        app_version=PRIVATE,
        user_id="private-user-id",
        supports_remote_control=True,
        supported_commands=[PRIVATE],
        now_playing=SimpleNamespace(item_id=PRIVATE, name=PRIVATE, media_type=PRIVATE),
        play_state=SimpleNamespace(is_paused=True, volume_level=80, is_muted=False),
    )
    sessions = SimpleNamespace(
        server_id=SERVER,
        server_name=PRIVATE,
        client=client,
        data={DEVICE: session},
        websocket_enabled=True,
        websocket=SimpleNamespace(connected=False),
        last_update_success=True,
        update_interval=timedelta(seconds=30),
    )
    server = SimpleNamespace(
        data={
            "has_pending_restart": True,
            "has_update_available": False,
            "running_tasks_count": 2,
            "library_scan_active": True,
            "scheduled_tasks": [{"Name": PRIVATE}],
            "devices": [{"Id": DEVICE}],
            "server_version": PRIVATE,
        },
        last_update_success=True,
        update_interval=timedelta(minutes=5),
    )
    library = SimpleNamespace(data={}, last_update_success=False, update_interval=None)
    entry = SimpleNamespace(
        entry_id="private-entry-id",
        unique_id=SERVER,
        data={"host": "private-host.local", "api_key": "private-api-key", "user_id": PRIVATE},
        options={"ignored_devices": [DEVICE], "nested": {PRIVATE: PRIVATE}},
        runtime_data=EmbyRuntimeData(sessions, server, library),
    )
    return SimpleNamespace(
        entry=entry, sessions=sessions, server=server, library=library, client=client
    )


def _assert_private(result: dict[str, object]) -> None:
    """Detect identifying content in keys, values, and nested structures."""
    assert "private-" not in json.dumps(result)
    assert "https://" not in json.dumps(result)


def _device(identifier: str, domain: str = DOMAIN) -> SimpleNamespace:
    return SimpleNamespace(identifiers={(domain, identifier)}, id=PRIVATE)


async def test_config_entry_snapshot(hass: HomeAssistant, snapshot: SimpleNamespace) -> None:
    """Only report safe aggregate health, settings, cache and efficiency metrics."""
    client = snapshot.client
    client.metrics.record_api_call(f"/Users/{PRIVATE}/Items?token={PRIVATE}", 20.0, error=True)
    client.metrics.record_api_call("/Sessions", 10.0)
    client.metrics.record_coordinator_update(PRIVATE, 12.0, success=False)
    store_artwork_policies(
        hass,
        {
            SERVER: {
                "allow_unmapped_users": False,
                "allow_shared_urls": False,
                "profiles": {PRIVATE: "private-profile"},
            }
        },
    )
    result = await async_get_config_entry_diagnostics(hass, snapshot.entry)
    _assert_private(result)
    assert result["status"] == "online"
    assert result["connection_status"] == {
        "websocket_enabled": True,
        "websocket_connected": False,
        "sessions": {
            "last_update_success": True,
            "update_interval_seconds": 30.0,
            "has_data": True,
        },
        "server": {"last_update_success": True, "update_interval_seconds": 300.0, "has_data": True},
        "library": {
            "last_update_success": False,
            "update_interval_seconds": None,
            "has_data": True,
        },
    }
    assert result["sessions"] == {"active_count": 1, "playing_count": 1}
    assert result["server_info"] == {
        "has_pending_restart": True,
        "has_update_available": False,
        "running_tasks_count": 2,
        "library_scan_active": True,
    }
    assert result["cache_stats"] == {"hits": 0, "misses": 0, "entries": 0}
    assert result["artwork_policy"] == {
        "configured": True,
        "allow_unmapped_users": False,
        "allow_shared_urls": False,
        "mapped_user_count": 1,
    }
    assert result["efficiency_metrics"]["api_calls"] == {"count": 2, "errors": 1, "avg_ms": 15.0}
    assert result["efficiency_metrics"]["coordinators"] == {
        "updates": 1,
        "failures": 1,
        "avg_duration_ms": 12.0,
    }


@pytest.mark.parametrize(
    "server_success,sessions_success,expected",
    [(True, False, "online"), (False, True, "unavailable")],
)
async def test_server_device_diagnostics(
    hass: HomeAssistant,
    snapshot: SimpleNamespace,
    server_success: bool,
    sessions_success: bool,
    expected: str,
) -> None:
    """Use the server coordinator, not the active client session lookup."""
    snapshot.server.last_update_success = server_success
    snapshot.sessions.last_update_success = sessions_success
    snapshot.sessions.data = {}
    result = await async_get_device_diagnostics(hass, snapshot.entry, _device(SERVER))
    _assert_private(result)
    assert result["device_type"] == "server"
    assert result["status"] == expected
    expected_count = 0 if sessions_success else None
    assert result["sessions"] == {"active_count": expected_count, "playing_count": expected_count}
    assert result["artwork_policy"] == {"configured": False}


async def test_client_online(hass: HomeAssistant, snapshot: SimpleNamespace) -> None:
    result = await async_get_device_diagnostics(hass, snapshot.entry, _device(DEVICE))
    _assert_private(result)
    assert result == {
        "device_type": "client",
        "status": "online",
        "supports_remote_control": True,
        "is_playing": True,
        "playback_state": {"is_paused": True, "is_muted": False},
    }
    session = snapshot.sessions.data[DEVICE]
    session.now_playing = session.play_state = None
    result = await async_get_device_diagnostics(hass, snapshot.entry, _device(DEVICE))
    assert result["is_playing"] is False
    assert result["playback_state"] is None


@pytest.mark.parametrize(
    "success,data,expected",
    [(True, {}, "offline"), (False, {}, "unavailable"), (True, None, "unavailable")],
)
async def test_client_missing(
    hass: HomeAssistant, snapshot: SimpleNamespace, success: bool, data: object, expected: str
) -> None:
    snapshot.sessions.last_update_success = success
    snapshot.sessions.data = data
    result = await async_get_device_diagnostics(hass, snapshot.entry, _device(DEVICE))
    assert result == {"device_type": "client", "status": expected}


async def test_stale_session_unavailable(hass: HomeAssistant, snapshot: SimpleNamespace) -> None:
    snapshot.sessions.last_update_success = False
    snapshot.sessions.websocket = None
    result = await async_get_device_diagnostics(hass, snapshot.entry, _device(DEVICE))
    assert result == {"device_type": "client", "status": "unavailable"}
    entry = await async_get_config_entry_diagnostics(hass, snapshot.entry)
    assert entry["connection_status"]["websocket_connected"] is False
    assert entry["sessions"] == {"active_count": None, "playing_count": None}


async def test_no_data(hass: HomeAssistant, snapshot: SimpleNamespace) -> None:
    snapshot.server.data = snapshot.sessions.data = None
    result = await async_get_config_entry_diagnostics(hass, snapshot.entry)
    assert result["status"] == "unavailable"
    assert result["sessions"] == {"active_count": None, "playing_count": None}
    assert result["server_info"] == {}


@pytest.mark.parametrize("runtime_missing", [True, False])
async def test_no_runtime(
    hass: HomeAssistant, snapshot: SimpleNamespace, runtime_missing: bool
) -> None:
    if runtime_missing:
        del snapshot.entry.runtime_data
    else:
        snapshot.entry.runtime_data = None
    assert await async_get_config_entry_diagnostics(hass, snapshot.entry) == {
        "status": "unavailable"
    }
    assert await async_get_device_diagnostics(hass, snapshot.entry, _device(SERVER)) == {
        "status": "unavailable"
    }


async def test_foreign_device(hass: HomeAssistant, snapshot: SimpleNamespace) -> None:
    assert await async_get_device_diagnostics(hass, snapshot.entry, _device(DEVICE, "foreign")) == {
        "error": "Device not found"
    }


async def test_diagnostics_does_not_request_refresh(
    hass: HomeAssistant, snapshot: SimpleNamespace
) -> None:
    """Diagnostics must not fetch data or access server credentials."""
    snapshot.client._session = MagicMock()
    snapshot.client._session.get.side_effect = AssertionError("unexpected I/O")
    await async_get_config_entry_diagnostics(hass, snapshot.entry)
    await async_get_device_diagnostics(hass, snapshot.entry, _device(SERVER))
    await async_get_device_diagnostics(hass, snapshot.entry, _device(DEVICE))
    assert snapshot.client._session.mock_calls == []
