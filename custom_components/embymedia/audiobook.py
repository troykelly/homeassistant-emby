"""Send an audiobook command only to its explicitly authorized Emby session."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components.media_player import DATA_COMPONENT
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, EMBY_TICKS_PER_SECOND, get_configured_user_id
from .exceptions import EmbyError
from .library_data import async_library_detail
from .library_metadata import audiobook_position
from .media_player import EmbyMediaPlayer

if TYPE_CHECKING:
    from homeassistant.core import Context, HomeAssistant

    from .coordinator import EmbyDataUpdateCoordinator
    from .models import EmbySession

_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_PLAYER = re.compile(r"media_player\.[a-z0-9_]+")
_NOT_AUTHORIZED = "You do not have permission to control the selected Emby player"
_NO_PLAYER = "The selected Emby player is unavailable for this profile"
_NO_SESSION = "The selected Emby player has no unique eligible session"
_PROFILE_CHANGED = "The Emby profile or player changed during audiobook selection"


def _request(data: Mapping[str, object]) -> tuple[str, str, str, str, int | None]:
    """Validate the command inputs even if called outside the service schema."""
    library = data.get("library_id")
    item = data.get("item_id")
    player = data.get("player_entity_id")
    mode = data.get("mode")
    index = data.get("chapter_index")
    if (
        not isinstance(library, str)
        or not _ID.fullmatch(library)
        or not isinstance(item, str)
        or not _ID.fullmatch(item)
        or not isinstance(player, str)
        or not _PLAYER.fullmatch(player)
        or not isinstance(mode, str)
        or mode not in ("start", "resume", "chapter")
        or (mode != "chapter" and "chapter_index" in data)
        or (mode == "chapter" and (type(index) is not int or index < 0))
    ):
        raise ServiceValidationError("Invalid audiobook playback selection")
    return library, item, player, mode, index if isinstance(index, int) else None


async def _async_require_control(hass: HomeAssistant, entity_id: str, context: Context) -> None:
    """Require a current HA user with explicit entity control permission."""
    user = await hass.auth.async_get_user(context.user_id) if context.user_id else None
    if (
        user is None
        or not user.is_active
        or user.system_generated
        or not user.permissions.check_entity(entity_id, POLICY_CONTROL)
    ):
        raise ServiceValidationError(_NOT_AUTHORIZED)


def _player_session(
    hass: HomeAssistant,
    coordinator: EmbyDataUpdateCoordinator,
    user_id: str,
    entity_id: str,
) -> tuple[EmbyMediaPlayer, EmbySession]:
    """Bind the registry entry and loaded entity to the exact coordinator."""
    if get_configured_user_id(coordinator.config_entry) != user_id:
        raise ServiceValidationError(_PROFILE_CHANGED)
    entry = er.async_get(hass).async_get(entity_id)
    component = hass.data.get(DATA_COMPONENT)
    player = component.get_entity(entity_id) if component is not None else None
    if (
        entry is None
        or entry.disabled
        or entry.platform != DOMAIN
        or entry.config_entry_id != coordinator.config_entry.entry_id
        or not isinstance(player, EmbyMediaPlayer)
        or player.entity_id != entity_id
        or player.coordinator is not coordinator
        or not player.available
        or (session := player.session) is None
        or session.user_id != user_id
        or not session.supports_remote_control
        or not session.device_id
        or not _ID.fullmatch(session.session_id)
        or entry.unique_id != f"{coordinator.server_id}_{session.device_id}"
    ):
        raise ServiceValidationError(_NO_PLAYER)
    return player, session


def _active_session(row: Mapping[str, object]) -> bool:
    """Use Emby's REST activity timestamp when the activity flag is absent."""
    if "IsActive" in row:
        return row["IsActive"] is True
    raw = row.get("LastActivityDate")
    if not isinstance(raw, str):
        return False
    try:
        last = datetime.fromisoformat(raw)
    except ValueError:
        return False
    if last.tzinfo is None:
        return False
    return timedelta() <= datetime.now(UTC) - last < timedelta(minutes=5)


def _require_live_session(sessions: object, expected: EmbySession, user_id: str) -> None:
    """Reject a shared device, duplicate ID, or incompatible live session."""
    if not isinstance(sessions, list) or any(not isinstance(row, dict) for row in sessions):
        raise ServiceValidationError(_NO_SESSION)
    matches = [
        row
        for row in sessions
        if row.get("DeviceId") == expected.device_id or row.get("Id") == expected.session_id
    ]
    if len(matches) != 1:
        raise ServiceValidationError(_NO_SESSION)
    row = matches[0]
    playable = row.get("PlayableMediaTypes")
    if (
        row.get("Id") != expected.session_id
        or row.get("DeviceId") != expected.device_id
        or row.get("UserId") != user_id
        or row.get("SupportsRemoteControl") is not True
        or not _active_session(row)
        or row.get("AdditionalUsers", []) != []
        or not isinstance(playable, list)
        or "Audio" not in playable
    ):
        raise ServiceValidationError(_NO_SESSION)


async def async_play_audiobook(
    hass: HomeAssistant,
    coordinator: EmbyDataUpdateCoordinator,
    user_id: str,
    data: Mapping[str, object],
    context: Context,
) -> dict[str, object]:
    """Request playback; never select a replacement session if the target changes."""
    from .library_actions import async_require_library_access

    library_id, item_id, entity_id, mode, chapter_index = _request(data)
    await _async_require_control(hass, entity_id, context)
    player, session = _player_session(hass, coordinator, user_id, entity_id)
    client = coordinator.client
    try:
        _require_live_session(await client.async_get_sessions(), session, user_id)
        item, collection_type = await async_library_detail(
            coordinator, user_id, library_id, item_id
        )
        if item.get("Id") != item_id:
            raise ServiceValidationError("The requested audiobook is unavailable")
        ticks = audiobook_position(item, collection_type, mode, chapter_index)
        await async_require_library_access(hass, coordinator, user_id, context)
        _require_live_session(await client.async_get_sessions(), session, user_id)
        await _async_require_control(hass, entity_id, context)
        current_player, current = _player_session(hass, coordinator, user_id, entity_id)
        if (
            current_player is not player
            or current.device_id != session.device_id
            or current.session_id != session.session_id
            or coordinator.client is not client
        ):
            raise ServiceValidationError(_PROFILE_CHANGED)
        # No await between the final local checks and submission. Emby receives
        # only the captured session ID, never a device or secondary target.
        await client.async_play_items(
            session.session_id, [item_id], start_position_ticks=ticks, play_command="PlayNow"
        )
    except EmbyError:
        raise HomeAssistantError("Emby could not complete the audiobook request") from None
    return {"requested": True, "position_seconds": ticks / EMBY_TICKS_PER_SECOND}
