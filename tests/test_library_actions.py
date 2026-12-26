"""Service boundary for dashboard library and audiobook actions (#704, #705)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.core import Context, HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.embymedia import library_actions
from custom_components.embymedia.artwork_policy import ArtworkPolicy
from custom_components.embymedia.const import CONF_USER_ID, DOMAIN, EmbyRuntimeData
from custom_components.embymedia.library_actions import async_require_library_access
from custom_components.embymedia.services import async_setup_services, async_unload_services
from tests.ha_test_support import MockConfigEntry

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

QUERY = "library_query"
DETAIL = "library_item"
PLAY = "play_audiobook"
ITEM = {"library_id": "library-1", "item_id": "item_1"}
PLAYER = {**ITEM, "player_entity_id": "media_player.target", "mode": "resume"}
PROFILE = "selected"
SERVER = "server"


@pytest.fixture
async def library(hass: HomeAssistant) -> AsyncIterator[MagicMock]:
    """A real server target, no registered player or playback sessions."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERVER, data={CONF_USER_ID: PROFILE})
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.LOADED)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, SERVER)}
    )
    coordinator = MagicMock(server_id=SERVER, config_entry=entry, data={})
    coordinator.client.async_get_users = AsyncMock(
        return_value=[{"Id": PROFILE, "Policy": {"IsDisabled": False}}]
    )
    entry.runtime_data = EmbyRuntimeData(
        coordinator, MagicMock(), MagicMock(), server_device_id=device.id
    )
    caller = MagicMock(id="viewer", is_active=True, is_admin=True, system_generated=False)
    context = Context(user_id=caller.id)
    handlers = MagicMock()
    handlers.async_library_query = AsyncMock(return_value={"items": []})
    handlers.async_library_item = AsyncMock(return_value={"title": "safe"})
    handlers.async_play_audiobook = AsyncMock(return_value={"status": "requested"})
    with (
        patch.multiple(
            library_actions,
            async_library_query=handlers.async_library_query,
            async_library_item=handlers.async_library_item,
            async_play_audiobook=handlers.async_play_audiobook,
        ),
        patch.object(hass.auth, "async_get_user", AsyncMock(return_value=caller)) as lookup,
    ):
        await async_setup_services(hass)
        yield MagicMock(
            entry=entry,
            device=device,
            coordinator=coordinator,
            caller=caller,
            context=context,
            handlers=handlers,
            lookup=lookup,
        )
        await async_unload_services(hass)
    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def _call(
    hass: HomeAssistant, library: MagicMock, name: str = QUERY, **data: object
) -> object:
    return await hass.services.async_call(
        DOMAIN,
        name,
        {"device_id": [library.device.id], **data},
        blocking=True,
        context=library.context,
        return_response=True,
    )


async def test_lifecycle_and_routing(hass: HomeAssistant, library: MagicMock) -> None:
    await async_setup_services(hass)
    for name in (QUERY, DETAIL, PLAY):
        assert hass.services.supports_response(DOMAIN, name) == SupportsResponse.ONLY
    assert await _call(hass, library, view="libraries") == {"items": []}
    args = (hass, library.coordinator, PROFILE)
    library.handlers.async_library_query.assert_awaited_once_with(
        *args, {"view": "libraries", "offset": 0, "limit": 25}
    )
    assert await _call(hass, library, DETAIL, device_id=library.device.id, **ITEM) == {
        "title": "safe"
    }
    library.handlers.async_library_item.assert_awaited_once_with(*args, ITEM)
    assert await _call(hass, library, PLAY, **PLAYER) == {"status": "requested"}
    library.handlers.async_play_audiobook.assert_awaited_once_with(*args, PLAYER, library.context)
    assert library.coordinator.client.async_get_users.await_count == 5
    await async_unload_services(hass)
    assert not any(hass.services.has_service(DOMAIN, name) for name in (QUERY, DETAIL, PLAY))


@pytest.mark.parametrize(
    "view",
    [
        "children",
        "genres",
        "recent",
        "continue_watching",
        "continue_listening",
        "recommendations",
        "artists",
    ],
)
async def test_page_bounds(hass: HomeAssistant, library: MagicMock, view: str) -> None:
    params = {"view": view, "library_id": "x" * 128, "limit": 50, "offset": 100_000}
    assert await _call(hass, library, **params) == {"items": []}
    library.handlers.async_library_query.assert_awaited_once_with(
        hass, library.coordinator, PROFILE, params
    )


@pytest.mark.parametrize(
    ("name", "data"),
    [
        (QUERY, {"view": "bogus"}),
        (QUERY, {"view": "children"}),
        (QUERY, {"view": "libraries", "library_id": "extra"}),
        (QUERY, {"view": "libraries", "user_id": "other"}),
        (QUERY, {"view": "libraries", "entity_id": "sensor.x"}),
        (QUERY, {"view": "libraries", "limit": True}),
        (QUERY, {"view": "libraries", "limit": 51}),
        (QUERY, {"view": "libraries", "limit": 0}),
        (QUERY, {"view": "libraries", "limit": "1"}),
        (QUERY, {"view": "libraries", "offset": -1}),
        (QUERY, {"view": "libraries", "offset": 100001}),
        (QUERY, {"view": "genres", "library_id": "lib", "parent_id": "parent"}),
        (QUERY, {"view": "children", "library_id": "lib", "parent_id": "p", "genre_id": "g"}),
        (QUERY, {"view": "libraries", "device_id": []}),
        (QUERY, {"view": "libraries", "device_id": ["one", "two"]}),
        (QUERY, {"view": "libraries", "device_id": 1}),
        (DETAIL, {**ITEM, "library_id": 1}),
        (DETAIL, {**ITEM, "item_id": "a" * 129}),
        (DETAIL, {**ITEM, "item_id": "ü"}),
        (DETAIL, {**ITEM, "item_id": "x\n"}),
        (DETAIL, {**ITEM, "item_id": "../other"}),
        (DETAIL, {"item_id": "missing"}),
        (PLAY, {**PLAYER, "mode": "chapter"}),
        (PLAY, {**PLAYER, "mode": "random"}),
        (PLAY, {**PLAYER, "mode": "chapter", "chapter_index": False}),
        (PLAY, {**PLAYER, "mode": "chapter", "chapter_index": -1}),
        (PLAY, {**PLAYER, "chapter_index": 0}),
        (PLAY, {**PLAYER, "player_entity_id": "sensor.test"}),
        (PLAY, {**PLAYER, "player_entity_id": "media_player.all,media_player.two"}),
    ],
)
async def test_strict_inputs(
    hass: HomeAssistant, library: MagicMock, name: str, data: dict[str, object]
) -> None:
    with pytest.raises(vol.Invalid):
        await _call(hass, library, name, **data)
    library.coordinator.client.async_get_users.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "disabled",
        "client",
        "unloaded",
        "disabled-entry",
        "wrong-entry",
        "replaced",
        "unscoped",
        "unsafe-id",
        "ambiguous",
        "wrong-server",
        "wrong-coordinator",
        "no-runtime",
    ],
)
async def test_invalid_server_or_profile(
    hass: HomeAssistant, library: MagicMock, case: str
) -> None:
    entry = library.entry
    registry = dr.async_get(hass)
    device_id = library.device.id
    if case == "missing":
        device_id = "missing"
    elif case == "disabled":
        registry.async_update_device(device_id, disabled_by=dr.DeviceEntryDisabler.USER)
    elif case == "client":
        device_id = registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, "client")}
        ).id
    elif case == "unloaded":
        entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    elif case == "disabled-entry":
        entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
        await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
        entry.mock_state(hass, ConfigEntryState.LOADED)
    elif case == "wrong-entry":
        hass.config_entries.async_update_entry(entry, unique_id="another")
    elif case == "replaced":
        entry.runtime_data.server_device_id = "replaced"
    elif case in ("unscoped", "unsafe-id"):
        hass.config_entries.async_update_entry(
            entry, data={CONF_USER_ID: "" if case == "unscoped" else "bad/id"}
        )
    elif case == "ambiguous":
        other = MockConfigEntry(domain=DOMAIN, unique_id="second")
        other.add_to_hass(hass)
        composite = MagicMock(disabled_by=None, config_entries={entry.entry_id, other.entry_id})
        with (
            patch.object(registry, "async_get", return_value=composite),
            pytest.raises(ServiceValidationError),
        ):
            await _call(hass, library, view="libraries", device_id=device_id)
        library.coordinator.client.async_get_users.assert_not_called()
        return
    elif case == "wrong-server":
        library.coordinator.server_id = "unrelated"
    elif case == "wrong-coordinator":
        library.coordinator.config_entry = MagicMock()
    else:
        del entry.runtime_data
    with pytest.raises(ServiceValidationError):
        await _call(hass, library, view="libraries", device_id=device_id)
    library.coordinator.client.async_get_users.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        "none",
        "unknown",
        "inactive",
        "system",
        "no-entities",
        "wrong-entity",
        "denied",
        "unmapped",
        "other-profile",
    ],
)
async def test_denied_before_profile_lookup(
    hass: HomeAssistant, library: MagicMock, case: str
) -> None:
    if case == "none":
        library.context = Context()
    elif case == "unknown":
        library.lookup.return_value = None
    elif case == "inactive":
        library.caller.is_active = False
    elif case == "system":
        library.caller.system_generated = True
    elif case in ("unmapped", "other-profile"):
        options = {
            "enabled": True,
            "allow_unmapped_users": case != "unmapped",
            "allow_shared_urls": True,
            "profiles": {"viewer": "second"} if case == "other-profile" else {},
        }
        hass.config_entries.async_update_entry(library.entry, options={"artwork_access": options})
    else:
        library.caller.is_admin = False
        if case != "no-entities":
            er.async_get(hass).async_get_or_create(
                "sensor",
                DOMAIN if case == "denied" else "foreign",
                "test",
                device_id=library.device.id,
                config_entry=library.entry,
            )
            library.caller.permissions.check_entity.return_value = False
    with pytest.raises(Unauthorized):
        await _call(hass, library, view="libraries")
    library.coordinator.client.async_get_users.assert_not_called()


async def test_read_only_access_without_session(hass: HomeAssistant, library: MagicMock) -> None:
    library.caller.is_admin = False
    entity = er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, "id", device_id=library.device.id, config_entry=library.entry
    )
    library.caller.permissions.check_entity.side_effect = lambda key, policy: (key, policy) == (
        entity.entity_id,
        POLICY_READ,
    )
    with patch(
        "custom_components.embymedia.library_actions.get_artwork_policy",
        return_value=ArtworkPolicy(allow_unmapped_users=False, profiles={"viewer": PROFILE}),
    ):
        assert await _call(hass, library, view="children", library_id="l", genre_id="g") == {
            "items": []
        }
        with pytest.raises(Unauthorized):
            await _call(hass, library, PLAY, **PLAYER)
    library.caller.permissions.check_entity.assert_called_with(entity.entity_id, POLICY_CONTROL)
    library.handlers.async_play_audiobook.assert_not_called()


@pytest.mark.parametrize(
    "phase", ["before", "after", "reconfigured", "new-runtime", "revoked", "returned-profile"]
)
async def test_stale_profile_rejected(hass: HomeAssistant, library: MagicMock, phase: str) -> None:
    user_check = library.coordinator.client.async_get_users
    if phase == "before":
        user_check.return_value = []
    elif phase == "after":
        user_check.side_effect = [
            user_check.return_value,
            [{"Id": PROFILE, "Policy": {"IsDisabled": True}}],
        ]
    elif phase == "reconfigured":
        library.handlers.async_library_query.side_effect = (
            lambda *_: hass.config_entries.async_update_entry(
                library.entry, data={CONF_USER_ID: "other"}
            )
        )
    elif phase == "new-runtime":
        library.handlers.async_library_query.side_effect = lambda *_: setattr(
            library.entry.runtime_data,
            "session_coordinator",
            MagicMock(server_id=SERVER, config_entry=library.entry),
        )
    elif phase == "revoked":
        library.handlers.async_library_query.side_effect = lambda *_: setattr(
            library.caller, "is_active", False
        )
    else:
        with (
            patch(
                "custom_components.embymedia.library_actions.async_require_browse_profile",
                return_value="unexpected",
            ),
            pytest.raises(ServiceValidationError),
        ):
            await _call(hass, library, view="libraries")
        return
    with pytest.raises((Unauthorized, ServiceValidationError)):
        await _call(hass, library, view="libraries")


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("private api_key"),
        TimeoutError("private url"),
        HomeAssistantError("private host"),
    ],
)
async def test_sanitized_upstream_failure(
    hass: HomeAssistant, library: MagicMock, exc: Exception
) -> None:
    library.handlers.async_library_item.side_effect = exc
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, library, DETAIL, **ITEM)
    assert "private" not in str(err.value)
    assert err.value.__cause__ is None


async def test_preserve_safe_validation_and_cancellation(
    hass: HomeAssistant, library: MagicMock
) -> None:
    for failure in (ServiceValidationError("Chapter unavailable"), asyncio.CancelledError()):
        library.handlers.async_play_audiobook.side_effect = failure
        with pytest.raises(type(failure)) as error:
            await _call(hass, library, PLAY, **{**PLAYER, "mode": "chapter", "chapter_index": 0})
        assert error.value is failure


async def test_playback_final_check(hass: HomeAssistant, library: MagicMock) -> None:
    await async_require_library_access(hass, library.coordinator, PROFILE, library.context)
    with pytest.raises(ServiceValidationError):
        await async_require_library_access(hass, library.coordinator, "stale", library.context)
    library.coordinator.server_id = "unknown"
    with pytest.raises(ServiceValidationError):
        await async_require_library_access(hass, library.coordinator, PROFILE, library.context)
