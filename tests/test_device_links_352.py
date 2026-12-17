"""Client-to-server device links in the real device registry (#352).

Home Assistant 2026.8 limits a device to one config entry, so two servers that
report the same client get one client device each. Before that release the
registry merges both into one shared row, which can have only one parent. The
integration keeps its identifiers on every version and does not move rows.
"""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import is_dataclass
from importlib.metadata import version
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SSL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import category_registry as cr
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers import restore_state as rs
from packaging.version import Version

from custom_components.embymedia.api import EmbyClient
from custom_components.embymedia.const import CONF_API_KEY, CONF_VERIFY_SSL, DOMAIN
from custom_components.embymedia.media_player import EmbyMediaPlayer
from tests.ha_test_support import MockConfigEntry

from .conftest import add_coordinator_mocks

CLIENT_ID = "shared-client"
SERVERS = ("server-1", "server-2")
TIMESTAMP = "2026-01-01T00:00:00+00:00"

HAS_PER_ENTRY_DEVICES = hasattr(dr, "async_get_device_id_by_identifier")
per_entry_registry = pytest.mark.skipif(
    not HAS_PER_ENTRY_DEVICES, reason="needs the per-config-entry registry (HA 2026.8+)"
)
shared_registry = pytest.mark.skipif(
    HAS_PER_ENTRY_DEVICES, reason="needs the shared device registry (before HA 2026.8)"
)


def test_core_2026_8_and_later_runs_per_entry_regressions() -> None:
    """Do not silently skip modern registry regressions on a supported Core."""
    if Version(version("homeassistant")) >= Version("2026.8.0"):
        assert HAS_PER_ENTRY_DEVICES


@pytest.fixture(autouse=True)
def emby_servers() -> Generator[None]:
    """Serve two Emby servers that both report the same client."""

    def create_client(*_args: object, **kwargs: object) -> MagicMock:
        server_id = str(kwargs["host"]).removesuffix(".local")
        client = create_autospec(EmbyClient, instance=True)
        client.async_validate_connection = AsyncMock(return_value=True)
        client.async_get_server_info = AsyncMock(
            return_value={"Id": server_id, "ServerName": server_id, "Version": "4.9.2.0"}
        )
        client.async_get_sessions = AsyncMock(
            return_value=[
                {
                    "Id": f"session-{server_id}",
                    "DeviceId": CLIENT_ID,
                    "DeviceName": "Living Room TV",
                    "Client": "Emby Theater",
                    "SupportsRemoteControl": True,
                }
            ]
        )
        client.async_get_users = AsyncMock(return_value=[])
        client.close = AsyncMock()
        add_coordinator_mocks(client)
        return client

    with (
        patch("custom_components.embymedia.EmbyClient", side_effect=create_client),
        patch(
            "custom_components.embymedia.coordinator.EmbyDataUpdateCoordinator.async_setup_websocket",
            new_callable=AsyncMock,
        ),
    ):
        yield


def _add_entries(hass: HomeAssistant) -> list[MockConfigEntry]:
    """Add one config entry per server."""
    entries = []
    for server_id in SERVERS:
        entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id=f"entry-{server_id}",
            title=server_id,
            unique_id=server_id,
            data={
                CONF_HOST: f"{server_id}.local",
                CONF_PORT: 8096,
                CONF_SSL: False,
                CONF_API_KEY: "key",
                CONF_VERIFY_SSL: True,
            },
        )
        entry.add_to_hass(hass)
        entries.append(entry)
    return entries


async def _setup(hass: HomeAssistant, entries: list[MockConfigEntry]) -> None:
    """Set up the integration, which sets up every entry."""
    assert await hass.config_entries.async_setup(entries[0].entry_id)
    await hass.async_block_till_done()
    assert [entry.state for entry in entries] == [ConfigEntryState.LOADED] * len(entries)


def _device(hass: HomeAssistant, entry: MockConfigEntry, identifier: str) -> dr.DeviceEntry:
    """Return the only device of the entry that has the identifier."""
    (device,) = (
        device
        for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        if (DOMAIN, identifier) in device.identifiers
    )
    return device


def _media_player(hass: HomeAssistant, server_id: str) -> er.RegistryEntry:
    """Return the media player registry entry of the client on a server."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("media_player", DOMAIN, f"{server_id}_{CLIENT_ID}")
    assert entity_id is not None
    entity = registry.async_get(entity_id)
    assert entity is not None
    return entity


def _assert_own_parents(hass: HomeAssistant, entries: list[MockConfigEntry]) -> list[str]:
    """Check that each entry has its own client and parent; return the client ids."""
    client_ids = []
    for entry, server_id in zip(entries, SERVERS, strict=True):
        devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        assert len(devices) == 2
        client = _device(hass, entry, CLIENT_ID)
        assert client.via_device_id == _device(hass, entry, server_id).id
        assert _media_player(hass, server_id).device_id == client.id
        client_ids.append(client.id)
    assert len(set(client_ids)) == len(entries)
    return client_ids


@per_entry_registry
async def test_same_client_on_two_servers_keeps_own_parent(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Each client device links to its own server, also after reloads."""
    entries = _add_entries(hass)
    await _setup(hass, entries)
    client_ids = _assert_own_parents(hass, entries)

    for entry in (*entries, entries[0]):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert _assert_own_parents(hass, entries) == client_ids

    assert "via_device" not in caplog.text


@per_entry_registry
async def test_client_device_info_uses_core_runtime_type(hass: HomeAssistant) -> None:
    """Construct Core's DeviceInfo and link the client to this entry's device."""
    entries = _add_entries(hass)
    await _setup(hass, entries)
    for entry, server_id in zip(entries, SERVERS, strict=True):
        coordinator = entry.runtime_data.session_coordinator
        info = EmbyMediaPlayer(coordinator, CLIENT_ID).device_info
        assert type(info) is (dr.DeviceInfo if is_dataclass(dr.DeviceInfo) else dict)
        parent_id = _device(hass, entry, server_id).id
        if is_dataclass(info):
            assert info.via_device_id == parent_id
        else:
            assert info["via_device_id"] == parent_id
    _assert_own_parents(hass, entries)


def _legacy_device(
    device_id: str, identifier: str, entry_ids: list[str], via_device_id: str | None
) -> dict[str, object]:
    """Return a device as HA 2026.2.3 stores it (device registry 1.12)."""
    return {
        "area_id": None,
        "config_entries": entry_ids,
        "config_entries_subentries": {entry_id: [None] for entry_id in entry_ids},
        "configuration_url": None,
        "connections": [],
        "created_at": TIMESTAMP,
        "disabled_by": None,
        "entry_type": None,
        "hw_version": None,
        "id": device_id,
        "identifiers": [[DOMAIN, identifier]],
        "labels": [],
        "manufacturer": "Emby",
        "model": None,
        "model_id": None,
        "modified_at": TIMESTAMP,
        "name_by_user": None,
        "name": identifier,
        "primary_config_entry": entry_ids[0],
        "serial_number": None,
        "sw_version": None,
        "via_device_id": via_device_id,
    }


def _legacy_media_player(server_id: str) -> dict[str, object]:
    """Return a media player as HA 2026.2.3 stores it (entity registry 1.20)."""
    return {
        "aliases": [],
        "area_id": None,
        "categories": {},
        "capabilities": None,
        "config_entry_id": f"entry-{server_id}",
        "config_subentry_id": None,
        "created_at": TIMESTAMP,
        "device_class": None,
        "device_id": "shared-row",
        "disabled_by": None,
        "entity_category": None,
        "entity_id": f"media_player.{server_id.replace('-', '_')}",
        "hidden_by": None,
        "icon": None,
        "id": f"entity-{server_id}",
        "has_entity_name": True,
        "labels": [],
        "modified_at": TIMESTAMP,
        "name": None,
        "object_id_base": None,
        "options": {},
        "original_device_class": None,
        "original_icon": None,
        "original_name": None,
        "platform": DOMAIN,
        "suggested_object_id": None,
        "supported_features": 0,
        "translation_key": None,
        "unique_id": f"{server_id}_{CLIENT_ID}",
        "previous_unique_id": None,
        "unit_of_measurement": None,
    }


@per_entry_registry
@pytest.mark.parametrize("load_registries", [False])
async def test_legacy_shared_client_row_is_split_by_core(
    hass: HomeAssistant, hass_storage: dict[str, object]
) -> None:
    """A stored shared row becomes one linked client per server; entities survive."""
    entries = _add_entries(hass)
    entry_ids = [entry.entry_id for entry in entries]
    hass_storage[dr.STORAGE_KEY] = {
        "version": 1,
        "minor_version": 12,
        "key": dr.STORAGE_KEY,
        "data": {
            "devices": [
                _legacy_device("row-1", "server-1", entry_ids[:1], None),
                _legacy_device("row-2", "server-2", entry_ids[1:], None),
                # The shared row could only point at one server.
                _legacy_device("shared-row", CLIENT_ID, entry_ids, "row-2"),
            ],
            "deleted_devices": [],
        },
    }
    legacy_entities = {server_id: _legacy_media_player(server_id) for server_id in SERVERS}
    legacy_entity_ids = {server_id: row["entity_id"] for server_id, row in legacy_entities.items()}
    hass_storage[er.STORAGE_KEY] = {
        "version": 1,
        "minor_version": 20,
        "key": er.STORAGE_KEY,
        "data": {
            "entities": list(legacy_entities.values()),
            "deleted_entities": [],
        },
    }
    dr.async_setup(hass)
    for registry in (ar, cr, dr, er, fr, ir, lr, rs):
        await registry.async_load(hass)

    # Core, not the integration setup, splits the stored row and moves its entities.
    split_ids = [_device(hass, entry, CLIENT_ID).id for entry in entries]
    assert len(set(split_ids)) == len(entries)
    for server_id, split_id in zip(SERVERS, split_ids, strict=True):
        entity = _media_player(hass, server_id)
        assert entity.device_id == split_id
        assert entity.id == legacy_entities[server_id]["id"]
        assert entity.entity_id == legacy_entity_ids[server_id]

    await _setup(hass, entries)

    client_ids = _assert_own_parents(hass, entries)
    assert client_ids == split_ids
    for server_id in SERVERS:
        entity = _media_player(hass, server_id)
        assert entity.id == f"entity-{server_id}"
        assert entity.entity_id == legacy_entity_ids[server_id]

    for entry in entries:
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert _assert_own_parents(hass, entries) == client_ids
    for server_id in SERVERS:
        entity = _media_player(hass, server_id)
        assert entity.id == legacy_entities[server_id]["id"]
        assert entity.entity_id == legacy_entity_ids[server_id]


@shared_registry
async def test_shared_registry_keeps_one_row_with_last_parent(hass: HomeAssistant) -> None:
    """Known limitation before HA 2026.8: one shared row, linked to the last writer."""
    entries = _add_entries(hass)
    await _setup(hass, entries)
    client = _device(hass, entries[0], CLIENT_ID)

    for entry, server_id in zip(entries, SERVERS, strict=True):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

        shared = [_device(hass, other, CLIENT_ID) for other in entries]
        assert {device.id for device in shared} == {client.id}
        assert shared[0].via_device_id == _device(hass, entry, server_id).id
        assert {_media_player(hass, other).device_id for other in SERVERS} == {client.id}


@pytest.mark.parametrize("has_helper", [True, False])
async def test_server_device_id_is_stored_only_with_lookup_helper(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, has_helper: bool
) -> None:
    """The presence of the HA helper, not a version string, selects the link type."""
    if has_helper:
        monkeypatch.setattr(dr, "async_get_device_id_by_identifier", MagicMock(), raising=False)
    else:
        monkeypatch.delattr(dr, "async_get_device_id_by_identifier", raising=False)
    entry = _add_entries(hass)[0]

    # No platforms: this checks the stored id against any registry version.
    with patch("custom_components.embymedia.PLATFORMS", []):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    expected = _device(hass, entry, "server-1").id if has_helper else None
    assert entry.runtime_data.server_device_id == expected
