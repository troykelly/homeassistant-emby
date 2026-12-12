"""Base entity for Emby integration."""

from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict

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


class _ClientDeviceFields(TypedDict, total=False):
    """Device info fields of an Emby client.

    Declares ``via_device_id``, which the DeviceInfo type of older supported
    Home Assistant versions does not have.
    """

    identifiers: set[tuple[str, str]]
    name: str
    manufacturer: str
    model: str
    sw_version: str | None
    via_device: tuple[str, str]
    via_device_id: str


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
        super().__init__(coordinator, frozenset({device_id}))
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
        fields: _ClientDeviceFields = {
            "identifiers": {(DOMAIN, self._device_id)},
            "name": self._get_device_name(self._prefix_key, self._prefix_default),
            "manufacturer": "Emby",
        }

        if (session := self.session) is not None:
            fields["model"] = session.client_name
            fields["sw_version"] = session.app_version

        # Link to this entry's own server device. Home Assistant rejects a device
        # info that sets both via_device_id and the deprecated via_device (#352).
        server_device_id = self.coordinator.config_entry.runtime_data.server_device_id
        if server_device_id is not None:
            fields["via_device_id"] = server_device_id
        else:
            fields["via_device"] = (DOMAIN, self.coordinator.server_id)

        # The pinned stubs (HA 2026.2.3) predate via_device_id.
        return DeviceInfo(**fields)  # type: ignore[typeddict-unknown-key,typeddict-item]

    @property
    def unique_id(self) -> str:
        """Return unique ID for the entity.

        Uses device_id which persists across session reconnections.
        """
        return f"{self.coordinator.server_id}_{self._device_id}"

    @property
    def suggested_object_id(self) -> str | None:
        """Return suggested object ID for entity ID generation.

        Home Assistant prepends the device name to the suggested object ID.
        The device name already carries the optional 'Emby' prefix (see
        device_info), so this entity returns None and lets Home Assistant
        derive the entity ID from the device name alone. Returning the device
        name here would repeat it in the entity ID (#377).

        Returns:
            None, so the entity ID is derived from the device name.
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
