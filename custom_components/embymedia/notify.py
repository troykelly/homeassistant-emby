"""Notify platform for Emby integration."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from homeassistant.components.notify import (
    NotifyEntity,
    NotifyEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_PREFIX_NOTIFY,
    DEFAULT_NOTIFICATION_TIMEOUT_MS,
    DEFAULT_PREFIX_NOTIFY,
    EmbyConfigEntry,
)
from .coordinator import SESSION_DISCOVERY_CONTEXT
from .entity import EmbyEntity
from .exceptions import EmbyConnectionError, EmbyError

if TYPE_CHECKING:
    from .coordinator import EmbyDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

# Limit concurrent notification sends to prevent overwhelming the Emby server
# Value of 1 means only one send_message action at a time per entity
# This is required for Home Assistant Integration Quality Scale Silver tier
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EmbyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Emby notify platform.

    Args:
        hass: Home Assistant instance.
        entry: Config entry.
        async_add_entities: Callback to add entities.
    """
    coordinator: EmbyDataUpdateCoordinator = entry.runtime_data.session_coordinator
    known_devices: set[str] = set()

    @callback
    def async_add_notify_entities() -> None:
        """Add notify entities for active sessions."""
        if coordinator.data is None:
            return

        new_entities: list[EmbyNotifyEntity] = []
        for device_id in coordinator.data:
            if device_id not in known_devices:
                _LOGGER.debug("Adding notify entity for device: %s", device_id)
                known_devices.add(device_id)
                new_entities.append(EmbyNotifyEntity(coordinator, device_id))

        if new_entities:
            async_add_entities(new_entities)

    # Add existing entities
    async_add_notify_entities()

    # Listen for new sessions
    entry.async_on_unload(
        coordinator.async_add_listener(async_add_notify_entities, SESSION_DISCOVERY_CONTEXT)
    )


class EmbyNotifyEntity(EmbyEntity, NotifyEntity):
    """Emby notification entity.

    Allows sending notifications to Emby clients via the standard
    Home Assistant notify service.
    """

    _attr_supported_features = NotifyEntityFeature.TITLE
    _attr_name: str | None = None  # Phase 11: Use device name only (no suffix)

    # Phase 11: Entity-specific prefix settings
    _prefix_key: str = CONF_PREFIX_NOTIFY
    _prefix_default: bool = DEFAULT_PREFIX_NOTIFY

    def __init__(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        device_id: str,
    ) -> None:
        """Initialize notify entity.

        Args:
            coordinator: Data update coordinator.
            device_id: Emby device ID.
        """
        super().__init__(coordinator, device_id)

    @property
    def unique_id(self) -> str:
        """Return unique ID for the entity.

        Appends '_notify' to distinguish from media_player entity.
        """
        return f"{self.coordinator.server_id}_{self._device_id}_notify"

    async def async_send_message(
        self,
        message: str,
        title: str | None = None,
    ) -> None:
        """Send notification to Emby client.

        Args:
            message: Message text to display.
            title: Optional notification title/header.
        """
        # Use inherited session property from EmbyEntity
        current_session = self.session
        if current_session is None:
            _LOGGER.warning(
                "Cannot send notification - session not found for device %s",
                self._device_id,
            )
            return

        header = title or ""

        try:
            await self.coordinator.client.async_send_message(
                session_id=current_session.session_id,
                text=message,
                header=header,
                timeout_ms=DEFAULT_NOTIFICATION_TIMEOUT_MS,
            )
            _LOGGER.debug(
                "Sent notification to %s: %s",
                self._device_id,
                message[:50] + "..." if len(message) > 50 else message,
            )
        except EmbyConnectionError as err:
            _LOGGER.error(
                "Failed to send notification to %s (connection error): %s",
                self._device_id,
                err,
            )
            raise HomeAssistantError(
                f"Failed to send notification to {self._notify_name()}: connection error"
            ) from err
        except EmbyError as err:
            _LOGGER.error(
                "Failed to send notification to %s: %s",
                self._device_id,
                err,
            )
            raise HomeAssistantError(
                f"Failed to send notification to {self._notify_name()}"
            ) from err

    def _notify_name(self) -> str:
        """Return the user-facing device name used in failure messages (no URLs/secrets)."""
        session = self.session
        if session is not None and session.device_name:
            return session.device_name
        return self._device_id


__all__ = ["EmbyNotifyEntity", "async_setup_entry"]
