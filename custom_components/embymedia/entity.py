"""Base entity for Emby integration."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_PREFIX_MEDIA_PLAYER,
    DEFAULT_PREFIX_MEDIA_PLAYER,
    DOMAIN,
)

if TYPE_CHECKING:
    from .coordinator import EmbyDataUpdateCoordinator
    from .models import EmbySession


class EmbyEntity(CoordinatorEntity["EmbyDataUpdateCoordinator"]):
    """Base class for Emby entities.

    Provides common functionality including:
    - Device info generation
    - Unique ID management
    - Availability based on session presence
    - Session data access

    Attributes:
        _device_id: The stable device identifier.
        _prefix_key: Config key for entity's prefix toggle.
        _prefix_default: Default value for prefix toggle.
    """

    _attr_has_entity_name = True

    # Subclasses should override these for their specific prefix settings
    _prefix_key: str = CONF_PREFIX_MEDIA_PLAYER
    _prefix_default: bool = DEFAULT_PREFIX_MEDIA_PLAYER

    def __init__(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        device_id: str,
    ) -> None:
        """Initialize the entity.

        Args:
            coordinator: The data update coordinator.
            device_id: The stable device identifier for this entity.
        """
        super().__init__(coordinator)
        self._device_id = device_id

    @property
    def session(self) -> EmbySession | None:
        """Return the current session data.

        Returns:
            The session if available, None otherwise.
        """
        result: EmbySession | None = self.coordinator.get_session(self._device_id)
        return result

    @property
    def available(self) -> bool:
        """Return True if entity is available.

        Entity is available when:
        - Coordinator has data
        - Session exists in coordinator data
        """
        return self.coordinator.last_update_success and self.session is not None

    def _server_device_id(self) -> str | None:
        """Return the registry id of the server device this entity belongs to.

        Home Assistant 2026.10 requires ``via_device_id`` to be a registry device
        id rather than an identifier tuple. The server device is registered in
        ``__init__.py`` before platforms load, so the lookup normally succeeds.

        Returns:
            The server device registry id, or None if it is not registered.
        """
        device = dr.async_get(self.coordinator.hass).async_get_device_by_identifier(
            (DOMAIN, self.coordinator.server_id),
            self.coordinator.config_entry.entry_id,
        )
        return device.id if device is not None else None

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information.

        Phase 11: Uses _get_device_name to support optional 'Emby' prefix.

        Returns:
            DeviceInfo for device registry.
        """
        session = self.session
        device_name = self._get_device_name(self._prefix_key, self._prefix_default)

        info = DeviceInfo(
            identifiers={(DOMAIN, self._device_id)},
            name=device_name,
            manufacturer="Emby",
        )
        if session is not None:
            info["model"] = session.client_name
            info["sw_version"] = session.app_version

        via_device_id = self._server_device_id()
        if via_device_id is not None:
            info["via_device_id"] = via_device_id
        return info

    @property
    def unique_id(self) -> str:
        """Return unique ID for the entity.

        Uses device_id which persists across session reconnections.
        """
        return f"{self.coordinator.server_id}_{self._device_id}"

    @property
    def suggested_object_id(self) -> str | None:
        """Return suggested object ID for entity ID generation.

        Returns None so Home Assistant derives the entity ID from the device
        name (which already carries the optional 'Emby' prefix). Returning the
        prefixed device name here would be prepended to again by Home
        Assistant 2026.10+, producing a doubled entity ID such as
        ``media_player.emby_x_emby_x``.

        Returns:
            None, letting Home Assistant generate the entity ID.
        """
        return None

    def _get_device_name(self, prefix_key: str, prefix_default: bool) -> str:
        """Get device name with optional 'Emby' prefix.

        Phase 11: Allows users to toggle 'Emby' prefix in device names via options.

        Args:
            prefix_key: The options key for this entity's prefix toggle
                       (e.g., CONF_PREFIX_MEDIA_PLAYER)
            prefix_default: The default value for the prefix toggle

        Returns:
            Device name with or without 'Emby' prefix based on user setting.
        """
        # Get the prefix toggle from options (with fallback to default)
        use_prefix: bool = self.coordinator.config_entry.options.get(prefix_key, prefix_default)

        session = self.session
        if session is not None:
            device_name = session.device_name
        else:
            # Fallback to short device ID
            device_name = f"Client {self._device_id[:8]}"

        if use_prefix:
            return f"Emby {device_name}"
        return device_name


__all__ = ["EmbyEntity"]
