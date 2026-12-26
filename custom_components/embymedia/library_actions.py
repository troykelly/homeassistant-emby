"""Response-only dashboard services for a selected Emby server and profile."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Final, cast

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .artwork_policy import get_artwork_policy, is_artwork_id
from .audiobook import async_play_audiobook
from .browse import async_require_browse_profile
from .const import DOMAIN, EmbyRuntimeData, get_configured_user_id
from .library_responses import async_library_item, async_library_query

if TYPE_CHECKING:
    from homeassistant.auth.models import User
    from homeassistant.core import Context, HomeAssistant, ServiceCall

    from .coordinator import EmbyDataUpdateCoordinator

LIBRARY_QUERY: Final = "library_query"
LIBRARY_ITEM: Final = "library_item"
PLAY_AUDIOBOOK: Final = "play_audiobook"
_INVALID_TARGET: Final = "Select one enabled Emby server device from a loaded config entry."
_INVALID_PROFILE: Final = "The configured Emby browsing profile could not be verified."
_FAILED_REQUEST: Final = "Emby could not complete the library request."


def _id(value: object) -> str:
    if isinstance(value, str) and is_artwork_id(value):
        return value
    raise vol.Invalid("Expected an ID of 1-128 ASCII letters, digits, underscores or hyphens")


def _device_id(value: object) -> str:
    if isinstance(value, list):
        if len(value) != 1:
            raise vol.Invalid("Select exactly one Emby server device")
        value = value[0]
    return _id(value)


def _integer(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise vol.Invalid("Expected an integer")
    return value


def _query_fields(data: dict[str, object]) -> dict[str, object]:
    view = data["view"]
    if ("library_id" in data) == (view == "libraries"):
        raise vol.Invalid("library_id is required except for the libraries view")
    nested = {"parent_id", "genre_id"}.intersection(data)
    if nested and (view != "children" or len(nested) != 1):
        raise vol.Invalid("Only the children view accepts either parent_id or genre_id")
    return data


def _chapter_fields(data: dict[str, object]) -> dict[str, object]:
    if ("chapter_index" in data) != (data["mode"] == "chapter"):
        raise vol.Invalid("chapter_index is required for chapter mode only")
    return data


def _player_entity_id(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value.startswith("media_player.")
        or not cv.valid_entity_id(value)
    ):
        raise vol.Invalid("Select one media_player entity")
    return value


_DEVICE_FIELDS: dict[object, object] = {vol.Required(ATTR_DEVICE_ID): _device_id}
_ITEM_FIELDS: dict[object, object] = {
    **_DEVICE_FIELDS,
    vol.Required("library_id"): _id,
    vol.Required("item_id"): _id,
}
_SCHEMAS = {
    LIBRARY_QUERY: vol.All(
        vol.Schema(
            {
                **_DEVICE_FIELDS,
                vol.Required("view"): vol.In(
                    (
                        "libraries",
                        "children",
                        "genres",
                        "recent",
                        "continue_watching",
                        "continue_listening",
                        "recommendations",
                        "artists",
                    )
                ),
                vol.Optional("library_id"): _id,
                vol.Optional("parent_id"): _id,
                vol.Optional("genre_id"): _id,
                vol.Optional("offset", default=0): vol.All(_integer, vol.Range(min=0, max=100_000)),
                vol.Optional("limit", default=25): vol.All(_integer, vol.Range(min=1, max=50)),
            }
        ),
        _query_fields,
    ),
    LIBRARY_ITEM: vol.Schema(_ITEM_FIELDS),
    PLAY_AUDIOBOOK: vol.All(
        vol.Schema(
            {
                **_ITEM_FIELDS,
                vol.Required("player_entity_id"): _player_entity_id,
                vol.Required("mode"): vol.In(("start", "resume", "chapter")),
                vol.Optional("chapter_index"): vol.All(_integer, vol.Range(min=0)),
            }
        ),
        _chapter_fields,
    ),
}


def _resolve_server(
    hass: HomeAssistant, device: dr.DeviceEntry | None
) -> EmbyDataUpdateCoordinator:
    """Resolve the registered server itself, not a client, child device or fallback."""
    if device is None or device.disabled_by is not None:
        raise ServiceValidationError(_INVALID_TARGET)
    entries = [
        candidate
        for entry_id in device.config_entries
        if (candidate := hass.config_entries.async_get_entry(entry_id)) is not None
        and candidate.domain == DOMAIN
    ]
    if len(entries) != 1:
        raise ServiceValidationError(_INVALID_TARGET)
    entry = entries[0]
    if entry.disabled_by is not None or entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(_INVALID_TARGET)
    runtime = getattr(entry, "runtime_data", None)
    if not isinstance(runtime, EmbyRuntimeData):
        raise ServiceValidationError(_INVALID_TARGET)
    coordinator = runtime.session_coordinator
    if (
        coordinator.config_entry is not entry
        or not is_artwork_id(coordinator.server_id)
        or (DOMAIN, coordinator.server_id) not in device.identifiers
        or entry.unique_id != coordinator.server_id
        or runtime.server_device_id not in (None, device.id)
    ):
        raise ServiceValidationError(_INVALID_TARGET)
    return coordinator


def _selected_profile(
    hass: HomeAssistant, coordinator: EmbyDataUpdateCoordinator, device_id: str
) -> str:
    if _resolve_server(hass, dr.async_get(hass).async_get(device_id)) is not coordinator:
        raise ServiceValidationError(_INVALID_TARGET)
    profile = get_configured_user_id(coordinator.config_entry)
    if not isinstance(profile, str) or not is_artwork_id(profile):
        raise ServiceValidationError(_INVALID_PROFILE)
    return profile


def _require_permissions(
    hass: HomeAssistant,
    coordinator: EmbyDataUpdateCoordinator,
    device_id: str,
    user: User | None,
    user_id: str,
    *,
    control: bool,
) -> None:
    if user is None or not user.is_active or user.system_generated:
        raise Unauthorized()
    entry = coordinator.config_entry
    if not user.is_admin:
        entities = [
            entity.entity_id
            for entity in er.async_entries_for_device(er.async_get(hass), device_id)
            if entity.platform == DOMAIN and entity.config_entry_id == entry.entry_id
        ]
        if not entities or not all(
            user.permissions.check_entity(entity_id, POLICY_READ)
            and (not control or user.permissions.check_entity(entity_id, POLICY_CONTROL))
            for entity_id in entities
        ):
            raise Unauthorized()
    policy = get_artwork_policy(hass, coordinator.server_id, entry.options)
    if policy is not None:
        mapped = policy.profiles.get(user.id)
        if mapped != user_id and (mapped is not None or not policy.allow_unmapped_users):
            raise Unauthorized()


async def _require_access(
    hass: HomeAssistant,
    coordinator: EmbyDataUpdateCoordinator,
    device_id: str,
    user_id: str,
    context: Context,
    *,
    control: bool,
) -> None:
    if context.user_id is None:
        raise Unauthorized()
    user = await hass.auth.async_get_user(context.user_id)
    if _selected_profile(hass, coordinator, device_id) != user_id:
        raise ServiceValidationError(_INVALID_PROFILE)
    _require_permissions(hass, coordinator, device_id, user, user_id, control=control)
    try:
        verified_profile = await async_require_browse_profile(coordinator, hass)
    except Exception:
        raise ServiceValidationError(_INVALID_PROFILE) from None
    user = await hass.auth.async_get_user(context.user_id)
    if verified_profile != user_id or _selected_profile(hass, coordinator, device_id) != user_id:
        raise ServiceValidationError(_INVALID_PROFILE)
    _require_permissions(hass, coordinator, device_id, user, user_id, control=control)


async def async_require_library_access(
    hass: HomeAssistant, coordinator: EmbyDataUpdateCoordinator, user_id: str, context: Context
) -> None:
    """Recheck the bound server/device and profile just before dispatching playback."""
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, coordinator.server_id)})
    if device is None:
        raise ServiceValidationError(_INVALID_TARGET)
    await _require_access(hass, coordinator, device.id, user_id, context, control=True)


async def _async_library_service(hass: HomeAssistant, call: ServiceCall) -> dict[str, object]:
    data = dict(call.data)
    device_id = cast("str", data.pop(ATTR_DEVICE_ID))
    coordinator = _resolve_server(hass, dr.async_get(hass).async_get(device_id))
    user_id = _selected_profile(hass, coordinator, device_id)
    playback = call.service == PLAY_AUDIOBOOK
    await _require_access(hass, coordinator, device_id, user_id, call.context, control=playback)
    try:
        if playback:
            return await async_play_audiobook(hass, coordinator, user_id, data, call.context)
        handler = async_library_query if call.service == LIBRARY_QUERY else async_library_item
        response = await handler(hass, coordinator, user_id, data)
    except (Unauthorized, ServiceValidationError):
        raise
    except Exception:
        raise HomeAssistantError(_FAILED_REQUEST) from None
    await _require_access(hass, coordinator, device_id, user_id, call.context, control=False)
    return response


@callback
def async_register_library_actions(hass: HomeAssistant) -> None:
    """Register the three response-only services alongside the existing services."""
    for service, schema in _SCHEMAS.items():
        hass.services.async_register(
            DOMAIN,
            service,
            partial(_async_library_service, hass),
            schema=schema,
            supports_response=SupportsResponse.ONLY,
        )


@callback
def async_unregister_library_actions(hass: HomeAssistant) -> None:
    """Remove only the three response-only services."""
    for service in _SCHEMAS:
        hass.services.async_remove(DOMAIN, service)
