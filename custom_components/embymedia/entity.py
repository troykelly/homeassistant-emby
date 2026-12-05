"""Base entity for Emby integration."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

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

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information.

        Phase 11: Uses _get_device_name to support optional 'Emby' prefix.

        Returns:
            DeviceInfo for device registry.
        """
        session = self.session
        device_name = self._get_device_name(self._prefix_key, self._prefix_default)

        if session is None:
            # Fallback device info when session not available
            return DeviceInfo(
                identifiers={(DOMAIN, self._device_id)},
                name=device_name,
                manufacturer="Emby",
                **self._via_server_device(),
            )

        return DeviceInfo(
            identifiers={(DOMAIN, self._device_id)},
            name=device_name,
            manufacturer="Emby",
            model=session.client_name,
            sw_version=session.app_version,
            **self._via_server_device(),
        )

    def _via_server_device(self) -> DeviceInfo:
        """Link the client device to the Emby server device.

        Home Assistant 2026.8 deprecates ``via_device`` (removed in 2027.8) in favor
        of ``via_device_id``. The server device is registered in ``async_setup_entry``
        before the platforms are forwarded, so its id can be looked up here. Home
        Assistant versions without the lookup helper keep using ``via_device``.
        """
        server_identifier = (DOMAIN, self.coordinator.server_id)
        get_device_id = getattr(dr, "async_get_device_id_by_identifier", None)
        if get_device_id is None:
            return {"via_device": server_identifier}
        try:
            # ``via_device_id`` is newer than the pinned HA DeviceInfo TypedDict.
            return cast(
                "DeviceInfo",
                {
                    "via_device_id": get_device_id(
                        self.coordinator.hass,
                        server_identifier,
                        config_entry_id=self.coordinator.config_entry.entry_id,
                    )
                },
            )
        except ValueError:
            return {}

    @property
    def unique_id(self) -> str:
        """Return unique ID for the entity.

        Uses device_id which persists across session reconnections.
        """
        return f"{self.coordinator.server_id}_{self._device_id}"

    @property
    def suggested_object_id(self) -> str | None:
        """Return suggested object ID for entity ID generation.

        This ensures the entity ID includes the 'Emby' prefix when the option
        is enabled, matching the device name. Without this override, the entity
        ID would be generated from the device name in the registry, which may
        not yet have the prefix applied during initial entity registration.

        Returns:
            Suggested object ID string (e.g., "emby_macos" or "macos").
        """
        return self._get_device_name(self._prefix_key, self._prefix_default)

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
