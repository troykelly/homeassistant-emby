"""Single config-entry reload owner for credential changes (issue #361).

HA deprecates a config entry update listener used together with reloading
methods in a config flow (HA Contributors blog, 2026-05-07). The reauth step
must therefore not both update entry data and call reload explicitly while a
listener also requests a reload. These tests pin exactly one unload and one
setup per credential change, and cover auth-failed recovery and options edits.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import ExitStack
from typing import Any, TypedDict
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.components.config.config_entries import OptionManagerFlowIndexView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.embymedia import async_setup_entry, async_unload_entry
from custom_components.embymedia.const import (
    CONF_API_KEY,
    CONF_ENABLE_WEBSOCKET,
    CONF_IGNORED_DEVICES,
    CONF_MAX_AUDIO_BITRATE,
    CONF_MAX_VIDEO_BITRATE,
    CONF_SCAN_INTERVAL,
    CONF_USER_ID,
    DOMAIN,
    get_configured_user_id,
)
from custom_components.embymedia.exceptions import EmbyAuthenticationError
from tests.ha_test_support import MockConfigEntry

from .conftest import add_coordinator_mocks

NEW_API_KEY = "rotated-api-key"


class _Lifecycle:
    """Counts setups/unloads and records websocket open/close per coordinator."""

    def __init__(self) -> None:
        self.setups = 0
        self.unloads = 0
        self.events: list[str] = []
        self.session_coordinators: list[MagicMock] = []
        self.client = MagicMock()

    def make_session_coordinator(self, **_kwargs: object) -> MagicMock:
        """Create a fresh session coordinator that records socket events."""
        index = len(self.session_coordinators)
        coordinator = _coordinator_mock()

        async def _setup_websocket(*_a: object, **_k: object) -> None:
            self.events.append(f"websocket_open:{index}")

        async def _shutdown_websocket(*_a: object, **_k: object) -> None:
            self.events.append(f"websocket_close:{index}")

        coordinator.async_setup_websocket = AsyncMock(side_effect=_setup_websocket)
        coordinator.async_shutdown_websocket = AsyncMock(side_effect=_shutdown_websocket)
        self.session_coordinators.append(coordinator)
        return coordinator


def _coordinator_mock() -> MagicMock:
    """Return a coordinator mock with string identity fields and no-op refresh."""
    coordinator = MagicMock()
    coordinator.server_id = "test-server-id-12345"
    coordinator.server_name = "Test Emby Server"
    coordinator.async_config_entry_first_refresh = AsyncMock()
    coordinator.data = {}
    coordinator.last_update_success = True
    return coordinator


@pytest.fixture
def life(mock_server_info: dict[str, Any]) -> Generator[_Lifecycle]:
    """Patch the integration once; expose counters and the shared client mock."""
    tracker = _Lifecycle()
    real_setup = async_setup_entry
    real_unload = async_unload_entry

    async def _counted_setup(hass: HomeAssistant, entry: MockConfigEntry) -> bool:
        tracker.setups += 1
        return await real_setup(hass, entry)

    async def _counted_unload(hass: HomeAssistant, entry: MockConfigEntry) -> bool:
        tracker.unloads += 1
        return await real_unload(hass, entry)

    client = tracker.client
    client.async_validate_connection = AsyncMock(return_value=True)
    client.async_get_server_info = AsyncMock(return_value=mock_server_info)
    client.close = AsyncMock()
    client.async_get_users = AsyncMock(return_value=[])
    add_coordinator_mocks(client)

    with (
        patch("custom_components.embymedia.EmbyClient", return_value=client),
        patch(
            "custom_components.embymedia.EmbyDataUpdateCoordinator",
            side_effect=tracker.make_session_coordinator,
        ),
        patch(
            "custom_components.embymedia.EmbyServerCoordinator",
            side_effect=lambda **_k: _coordinator_mock(),
        ),
        patch(
            "custom_components.embymedia.EmbyLibraryCoordinator",
            side_effect=lambda **_k: _coordinator_mock(),
        ),
        patch("custom_components.embymedia.async_setup_entry", side_effect=_counted_setup),
        patch("custom_components.embymedia.async_unload_entry", side_effect=_counted_unload),
    ):
        yield tracker


def _loaded_entry(
    *,
    options: dict[str, object] | None = None,
) -> MockConfigEntry:
    """Build an entry that the integration can load."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Test Emby Server",
        data={
            "host": "emby.local",
            "port": 8096,
            "ssl": False,
            CONF_API_KEY: "old-api-key",
            "verify_ssl": True,
        },
        options=options or {CONF_ENABLE_WEBSOCKET: True},
        unique_id="test-server-id-12345",
        version=1,
    )


def _patch_reauth_validation(stack: ExitStack, mock_server_info: dict[str, Any]) -> None:
    """Make the config flow's own validation succeed for the new key.

    The flow builds its own client; the integration client is the shared mock
    from the ``life`` fixture. Both expose the same successful server info.
    """
    flow_client = MagicMock()
    flow_client.async_validate_connection = AsyncMock(return_value=True)
    flow_client.async_get_server_info = AsyncMock(return_value=mock_server_info)
    flow_client.async_get_users = AsyncMock(return_value=[])
    stack.enter_context(
        patch("custom_components.embymedia.config_flow.EmbyClient", return_value=flow_client)
    )


async def _run_reauth(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, Any]:
    """Drive a reauth flow for ``entry`` to completion with a new key."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_REAUTH,
            "entry_id": entry.entry_id,
        },
        data=entry.data,
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: NEW_API_KEY},
    )
    await hass.async_block_till_done()
    return result


class TestCredentialChangeReloadsOnce:
    """Acceptance (1): a loaded entry with a listener reloads exactly once."""

    @pytest.mark.asyncio
    async def test_loaded_entry_credential_change_unloads_and_sets_up_once(
        self,
        hass: HomeAssistant,
        life: _Lifecycle,
        mock_server_info: dict[str, Any],
    ) -> None:
        """A credential change on a loaded entry: one unload, one setup."""
        entry = _loaded_entry()
        entry.add_to_hass(hass)

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        # Baseline before the credential change.
        assert life.setups == 1
        assert life.unloads == 0

        with ExitStack() as stack:
            _patch_reauth_validation(stack, mock_server_info)
            result = await _run_reauth(hass, entry)

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"
        assert entry.data[CONF_API_KEY] == NEW_API_KEY
        assert entry.state is ConfigEntryState.LOADED
        # Exactly one reload: one additional unload and one additional setup.
        assert life.unloads == 1
        assert life.setups == 2


class TestAuthFailedRecovery:
    """Acceptance (2): an auth-failed entry recovers with a single reload."""

    @pytest.mark.asyncio
    async def test_auth_failed_entry_recovers_with_single_reload(
        self,
        hass: HomeAssistant,
        life: _Lifecycle,
        mock_server_info: dict[str, Any],
    ) -> None:
        """Auth-failed entry (no listener): reauth recovers with one setup."""
        entry = _loaded_entry()
        entry.add_to_hass(hass)

        life.client.async_validate_connection = AsyncMock(
            side_effect=EmbyAuthenticationError("Invalid API key")
        )
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.SETUP_ERROR
        life.client.async_validate_connection = AsyncMock(return_value=True)
        setups_before_recovery = life.setups
        unloads_before_recovery = life.unloads

        with ExitStack() as stack:
            _patch_reauth_validation(stack, mock_server_info)
            result = await _run_reauth(hass, entry)

        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"
        assert entry.data[CONF_API_KEY] == NEW_API_KEY
        assert entry.state is ConfigEntryState.LOADED
        # A failed entry was never loaded, so recovery is one setup and no unload.
        assert life.setups == setups_before_recovery + 1
        assert life.unloads == unloads_before_recovery


class _SerializedField(TypedDict, total=False):
    """Options API field properties used by the regression checks."""

    name: str
    type: str
    optional: bool
    valueMin: int
    default: object
    description: dict[str, object]


async def _get_serialized_options_fields(
    hass: HomeAssistant, entry: MockConfigEntry
) -> dict[str, _SerializedField]:
    """Use the installed Core version's options API serialization path."""
    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "general"}
    )
    assert result["type"] is FlowResultType.FORM
    view = OptionManagerFlowIndexView(manager)
    # Stop before HTTP transport; Core chooses the serializer for this version.
    fields: list[_SerializedField] = view._prepare_result_json(result)["data_schema"]
    return {field["name"]: field for field in fields}


class TestOptionsEditReloadsOnce:
    """Acceptance (2): an ordinary options edit reloads exactly once."""

    @pytest.mark.parametrize(
        "stored_bitrates",
        [{}, {CONF_MAX_VIDEO_BITRATE: None, CONF_MAX_AUDIO_BITRATE: None}],
        ids=["not-stored", "previously-cleared"],
    )
    @pytest.mark.asyncio
    async def test_unset_bitrates_serialize_with_null_defaults(
        self,
        hass: HomeAssistant,
        stored_bitrates: dict[str, object],
    ) -> None:
        """An untouched bitrate must not inherit the input's minimum of 1."""
        entry = _loaded_entry(options={CONF_SCAN_INTERVAL: 15, **stored_bitrates})
        entry.add_to_hass(hass)

        fields = await _get_serialized_options_fields(hass, entry)
        for key in (CONF_MAX_VIDEO_BITRATE, CONF_MAX_AUDIO_BITRATE):
            assert fields[key]["type"] == "integer"
            assert fields[key]["optional"] is True
            assert fields[key]["valueMin"] == 1
            assert fields[key]["default"] is None
            assert fields[key].get("description", {}).get("suggested_value") is None

    @pytest.mark.asyncio
    async def test_stored_bitrates_serialize_as_suggestions(
        self,
        hass: HomeAssistant,
    ) -> None:
        """The form displays stored caps but validation does not restore cleared ones."""
        bitrates = {CONF_MAX_VIDEO_BITRATE: 4000000, CONF_MAX_AUDIO_BITRATE: 192000}
        entry = _loaded_entry(options=bitrates)
        entry.add_to_hass(hass)

        fields = await _get_serialized_options_fields(hass, entry)
        for key, value in bitrates.items():
            assert fields[key]["description"]["suggested_value"] == value
            assert fields[key]["default"] is None

    @pytest.mark.parametrize(
        ("cleared_fields", "expected_bitrates"),
        [
            (
                {CONF_MAX_AUDIO_BITRATE: 192000},  # Frontend omits blank fields.
                {CONF_MAX_VIDEO_BITRATE: None, CONF_MAX_AUDIO_BITRATE: 192000},
            ),
            (
                {CONF_IGNORED_DEVICES: "", CONF_MAX_VIDEO_BITRATE: None},
                {CONF_MAX_VIDEO_BITRATE: None, CONF_MAX_AUDIO_BITRATE: None},
            ),
            (
                {CONF_IGNORED_DEVICES: "", CONF_MAX_AUDIO_BITRATE: None},
                {CONF_MAX_VIDEO_BITRATE: None, CONF_MAX_AUDIO_BITRATE: None},
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_options_flow_reloads_once(
        self,
        hass: HomeAssistant,
        life: _Lifecycle,
        cleared_fields: dict[str, int | str | None],
        expected_bitrates: dict[str, int | None],
    ) -> None:
        """Saving edits preserves unrelated options and reloads exactly once."""
        unrelated = {"future_option": {"enabled": True}, CONF_USER_ID: "legacy-user"}
        entry = _loaded_entry(
            options={
                **unrelated,
                CONF_ENABLE_WEBSOCKET: True,
                CONF_SCAN_INTERVAL: 15,
                CONF_IGNORED_DEVICES: "Browser",
                CONF_MAX_VIDEO_BITRATE: 4000000,
                CONF_MAX_AUDIO_BITRATE: 192000,
            }
        )
        entry.add_to_hass(hass)

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert life.setups == 1
        assert CONF_USER_ID not in entry.data
        assert get_configured_user_id(entry) == "legacy-user"

        result = await hass.config_entries.options.async_init(entry.entry_id)

        assert result["type"] is FlowResultType.MENU

        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "general"}
        )
        assert result["type"] is FlowResultType.FORM
        # Suggested values still display the current settings, but unlike
        # defaults they are not restored by validation after a user clears them.
        suggested_values = {
            str(field): (field.description or {}).get("suggested_value")
            for field in result["data_schema"].schema
        }
        assert suggested_values[CONF_IGNORED_DEVICES] == "Browser"
        assert suggested_values[CONF_MAX_VIDEO_BITRATE] == 4000000
        assert suggested_values[CONF_MAX_AUDIO_BITRATE] == 192000
        assert CONF_USER_ID not in suggested_values
        assert "future_option" not in suggested_values
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_SCAN_INTERVAL: 30,
                CONF_ENABLE_WEBSOCKET: False,
                **cleared_fields,
            },
        )
        await hass.async_block_till_done()

        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options[CONF_SCAN_INTERVAL] == 30
        assert entry.options[CONF_ENABLE_WEBSOCKET] is False
        assert entry.options[CONF_IGNORED_DEVICES] == ""
        assert {key: entry.options[key] for key in expected_bitrates} == expected_bitrates
        assert {key: entry.options.get(key) for key in unrelated} == unrelated
        assert get_configured_user_id(entry) == "legacy-user"
        assert entry.state is ConfigEntryState.LOADED
        assert life.unloads == 1
        assert life.setups == 2

    @pytest.mark.asyncio
    async def test_cancel_options_flow_leaves_options_unchanged(
        self,
        hass: HomeAssistant,
        life: _Lifecycle,
    ) -> None:
        """Cancel leaves the stored map intact and does not request a reload."""
        options = {
            CONF_USER_ID: "legacy-user",
            "future_option": {"enabled": True},
            CONF_MAX_AUDIO_BITRATE: 192000,
        }
        entry = _loaded_entry(options=options)
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        result = await hass.config_entries.options.async_init(entry.entry_id)

        assert result["type"] is FlowResultType.MENU

        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "general"}
        )
        assert result["type"] is FlowResultType.FORM
        hass.config_entries.options.async_abort(result["flow_id"])
        await hass.async_block_till_done()

        assert entry.options == options
        assert entry.state is ConfigEntryState.LOADED
        assert life.unloads == 0
        assert life.setups == 1


class TestOldSocketsClosedAcrossReload:
    """Acceptance (2): old sockets must not survive a reload."""

    @pytest.mark.asyncio
    async def test_credential_change_closes_old_websocket_before_new_one_opens(
        self,
        hass: HomeAssistant,
        life: _Lifecycle,
        mock_server_info: dict[str, Any],
    ) -> None:
        """The old websocket is closed, then the new one opens exactly once."""
        entry = _loaded_entry()
        entry.add_to_hass(hass)

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert life.events == ["websocket_open:0"]

        with ExitStack() as stack:
            _patch_reauth_validation(stack, mock_server_info)
            await _run_reauth(hass, entry)

        assert life.events == [
            "websocket_open:0",
            "websocket_close:0",
            "websocket_open:1",
        ]
        old, new = life.session_coordinators
        assert old is not new
        old.async_shutdown_websocket.assert_awaited_once()
        new.async_setup_websocket.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_options_edit_closes_old_websocket_before_new_one_opens(
        self,
        hass: HomeAssistant,
        life: _Lifecycle,
    ) -> None:
        """An options edit also tears down the old websocket across the reload."""
        entry = _loaded_entry()
        entry.add_to_hass(hass)

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        result = await hass.config_entries.options.async_init(entry.entry_id)

        assert result["type"] is FlowResultType.MENU

        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "general"}
        )
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            {"scan_interval": 30, CONF_ENABLE_WEBSOCKET: True},
        )
        await hass.async_block_till_done()

        assert life.events == [
            "websocket_open:0",
            "websocket_close:0",
            "websocket_open:1",
        ]
