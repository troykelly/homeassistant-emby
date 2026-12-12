"""Sensor platform for Emby integration."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import EmbyDataUpdateCoordinator
from .coordinator_sensors import (
    EmbyLibraryCoordinator,
    EmbyServerCoordinator,
)
from .sensor_discovery import (
    EmbyContinueWatchingSensor,
    EmbyNextUpSensor,
    EmbyRecentlyAddedSensor,
    EmbySuggestionsSensor,
    EmbyUserFavoritesCountSensor,
    EmbyUserInProgressCountSensor,
    EmbyUserPlayedCountSensor,
    EmbyUserPlaylistCountSensor,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .const import EmbyConfigEntry

_LOGGER = logging.getLogger(__name__)

# Sensors are read-only and use coordinators for updates
# Value of 0 means no limit - coordinator handles update synchronization
# This is required for Home Assistant Integration Quality Scale Silver tier
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EmbyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Emby sensors from a config entry.

    Args:
        hass: Home Assistant instance.
        config_entry: Config entry for the integration.
        async_add_entities: Callback to add entities.
    """
    runtime_data = config_entry.runtime_data
    server_coordinator: EmbyServerCoordinator = runtime_data.server_coordinator
    library_coordinator: EmbyLibraryCoordinator = runtime_data.library_coordinator
    session_coordinator: EmbyDataUpdateCoordinator = runtime_data.session_coordinator
    discovery_coordinators = runtime_data.discovery_coordinators
    server_name = server_coordinator.server_name

    entities: list[SensorEntity] = [
        # Server info sensors
        EmbyVersionSensor(server_coordinator),
        EmbyRunningTasksSensor(server_coordinator),
        # Session sensors
        EmbyActiveSessionsSensor(session_coordinator),
        EmbyPlayingSessionsSensor(session_coordinator),
        EmbyTranscodingSessionCountSensor(session_coordinator),
        # Library count sensors
        EmbyMovieCountSensor(library_coordinator, server_name),
        EmbySeriesCountSensor(library_coordinator, server_name),
        EmbyEpisodeCountSensor(library_coordinator, server_name),
        EmbySongCountSensor(library_coordinator, server_name),
        EmbyAlbumCountSensor(library_coordinator, server_name),
        EmbyArtistCountSensor(library_coordinator, server_name),
        # Playlist sensor (Phase 17)
        EmbyPlaylistCountSensor(library_coordinator, server_name),
        # Collection sensor (Phase 19)
        EmbyCollectionCountSensor(library_coordinator, server_name),
        # Live TV sensors (Phase 16)
        EmbyRecordingCountSensor(server_coordinator),
        EmbyActiveRecordingsSensor(server_coordinator),
        EmbyScheduledTimerCountSensor(server_coordinator),
        EmbySeriesTimerCountSensor(server_coordinator),
        # Activity & Device sensors (Phase 18)
        EmbyLastActivitySensor(server_coordinator),
        EmbyConnectedDevicesSensor(server_coordinator),
        # Plugin sensor (Phase 20)
        EmbyPluginCountSensor(server_coordinator),
        # Watch Statistics uses session coordinator for playback tracking
        EmbyWatchStatisticsSensor(session_coordinator),
    ]

    # Add discovery sensors for each user's coordinator
    # When admin context: creates sensors for ALL users (e.g., "troy Next Up", "matty Next Up")
    # When specific user: creates sensors for that user only
    for coordinator in discovery_coordinators.values():
        entities.extend(
            [
                # Discovery content sensors
                EmbyNextUpSensor(coordinator, server_name),
                EmbyContinueWatchingSensor(coordinator, server_name),
                EmbyRecentlyAddedSensor(coordinator, server_name),
                EmbySuggestionsSensor(coordinator, server_name),
                # Per-user count sensors
                EmbyUserFavoritesCountSensor(coordinator, server_name),
                EmbyUserPlayedCountSensor(coordinator, server_name),
                EmbyUserInProgressCountSensor(coordinator, server_name),
                EmbyUserPlaylistCountSensor(coordinator, server_name),
            ]
        )

    # Add per-user watch statistics sensors
    # Uses session_coordinator for playback tracking, discovery_coordinators for user info
    for user_id, user_coordinator in discovery_coordinators.items():
        entities.append(
            EmbyUserWatchStatisticsSensor(
                coordinator=session_coordinator,
                user_id=user_id,
                user_name=user_coordinator.user_name,
            )
        )

    async_add_entities(entities)


# =============================================================================
# Server Sensors
# =============================================================================


class EmbyServerSensorBase(
    CoordinatorEntity[EmbyServerCoordinator],
    SensorEntity,
):
    """Base class for Emby server sensors."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: EmbyServerCoordinator) -> None:
        """Initialize the sensor.

        Args:
            coordinator: The server data coordinator.
        """
        super().__init__(coordinator)

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.server_id)},
            name=self.coordinator.server_name,
            manufacturer="Emby",
            model="Emby Server",
        )

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        return self.coordinator.last_update_success and self.coordinator.data is not None


class EmbyVersionSensor(EmbyServerSensorBase):
    """Sensor for Emby server version.

    Shows the current version of the Emby server software.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:information"
    _attr_translation_key = "server_version"

    def __init__(self, coordinator: EmbyServerCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.server_id}_server_version"

    @property
    def native_value(self) -> str | None:
        """Return the server version."""
        if self.coordinator.data is None:
            return None
        return str(self.coordinator.data.get("server_version", "Unknown"))


class EmbyRunningTasksSensor(EmbyServerSensorBase):
    """Sensor for running scheduled tasks count.

    Shows the number of currently running scheduled tasks.
    """

    _attr_icon = "mdi:cog-sync"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "running_tasks"

    def __init__(self, coordinator: EmbyServerCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.server_id}_running_tasks"

    @property
    def native_value(self) -> int | None:
        """Return the number of running tasks."""
        if self.coordinator.data is None:
            return None
        return int(self.coordinator.data.get("running_tasks_count", 0))


# =============================================================================
# Session Sensors
# =============================================================================


class EmbySessionSensorBase(
    CoordinatorEntity[EmbyDataUpdateCoordinator],
    SensorEntity,
):
    """Base class for Emby session sensors."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: EmbyDataUpdateCoordinator) -> None:
        """Initialize the sensor.

        Args:
            coordinator: The session data coordinator.
        """
        super().__init__(coordinator)

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.server_id)},
            name=self.coordinator.server_name,
            manufacturer="Emby",
            model="Emby Server",
        )

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        return self.coordinator.last_update_success and self.coordinator.data is not None


class EmbyActiveSessionsSensor(EmbySessionSensorBase):
    """Sensor for connected sessions count.

    Shows the number of currently connected clients (regardless of playback state).
    This counts all devices that have an active session with the Emby server,
    including idle devices that are not currently playing media.

    For counting only sessions that are actively playing media,
    see EmbyPlayingSessionsSensor.
    """

    _attr_icon = "mdi:account-multiple"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "active_sessions"

    def __init__(self, coordinator: EmbyDataUpdateCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.server_id}_active_sessions"

    @property
    def native_value(self) -> int:
        """Return the number of connected sessions."""
        if self.coordinator.data is None:
            return 0
        return len(self.coordinator.data)


class EmbyTranscodingSessionCountSensor(EmbySessionSensorBase):
    """Count sessions with confirmed video transcode data, including unknown class.

    Audio-only transcodes do not count because they are not video transcoding.
    """

    _attr_icon = "mdi:video"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "transcoding_sessions"

    def __init__(self, coordinator: EmbyDataUpdateCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.server_id}_transcoding_sessions"

    @property
    def native_value(self) -> int | None:
        """Return sessions with confirmed transcode telemetry, including unknown class."""
        sessions = self.coordinator.transcoding_sessions
        if sessions is None or not self.coordinator.last_update_success:
            return None
        return sum(1 for session in sessions.values() if session.has_transcoding_info)


class EmbyPlayingSessionsSensor(EmbySessionSensorBase):
    """Sensor for playing sessions count.

    Shows the number of sessions that are actively playing media.
    This counts only devices where playback is in progress (is_playing=True),
    not idle connected devices.

    For counting all connected sessions regardless of playback state,
    see EmbyActiveSessionsSensor.
    """

    _attr_icon = "mdi:play-circle"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "playing_sessions"

    def __init__(self, coordinator: EmbyDataUpdateCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.server_id}_playing_sessions"

    @property
    def native_value(self) -> int:
        """Return the number of sessions actively playing media."""
        if self.coordinator.data is None:
            return 0
        return sum(1 for session in self.coordinator.data.values() if session.is_playing)


# =============================================================================
# Library Count Sensors
# =============================================================================


class EmbyLibrarySensorBase(
    CoordinatorEntity[EmbyLibraryCoordinator],
    SensorEntity,
):
    """Base class for Emby library sensors."""

    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: EmbyLibraryCoordinator,
        server_name: str,
    ) -> None:
        """Initialize the sensor.

        Args:
            coordinator: The library data coordinator.
            server_name: The server name for device info.
        """
        super().__init__(coordinator)
        self._server_name = server_name

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.server_id)},
            name=self._server_name,
            manufacturer="Emby",
            model="Emby Server",
        )

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        return self.coordinator.last_update_success and self.coordinator.data is not None


class EmbyMovieCountSensor(EmbyLibrarySensorBase):
    """Sensor for movie count.

    Shows the total number of movies in the library.
    """

    _attr_icon = "mdi:movie"
    _attr_translation_key = "movie_count"

    def __init__(self, coordinator: EmbyLibraryCoordinator, server_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, server_name)
        self._attr_unique_id = f"{coordinator.server_id}_movie_count"

    @property
    def native_value(self) -> int | None:
        """Return the movie count."""
        if self.coordinator.data is None:
            return None
        return int(self.coordinator.data.get("movie_count", 0))


class EmbySeriesCountSensor(EmbyLibrarySensorBase):
    """Sensor for TV series count.

    Shows the total number of TV series in the library.
    """

    _attr_icon = "mdi:television"
    _attr_translation_key = "series_count"

    def __init__(self, coordinator: EmbyLibraryCoordinator, server_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, server_name)
        self._attr_unique_id = f"{coordinator.server_id}_series_count"

    @property
    def native_value(self) -> int | None:
        """Return the series count."""
        if self.coordinator.data is None:
            return None
        return int(self.coordinator.data.get("series_count", 0))


class EmbyEpisodeCountSensor(EmbyLibrarySensorBase):
    """Sensor for episode count.

    Shows the total number of TV episodes in the library.
    """

    _attr_icon = "mdi:television-play"
    _attr_translation_key = "episode_count"

    def __init__(self, coordinator: EmbyLibraryCoordinator, server_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, server_name)
        self._attr_unique_id = f"{coordinator.server_id}_episode_count"

    @property
    def native_value(self) -> int | None:
        """Return the episode count."""
        if self.coordinator.data is None:
            return None
        return int(self.coordinator.data.get("episode_count", 0))


class EmbySongCountSensor(EmbyLibrarySensorBase):
    """Sensor for song count.

    Shows the total number of songs in the library.
    """

    _attr_icon = "mdi:music"
    _attr_translation_key = "song_count"

    def __init__(self, coordinator: EmbyLibraryCoordinator, server_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, server_name)
        self._attr_unique_id = f"{coordinator.server_id}_song_count"

    @property
    def native_value(self) -> int | None:
        """Return the song count."""
        if self.coordinator.data is None:
            return None
        return int(self.coordinator.data.get("song_count", 0))


class EmbyAlbumCountSensor(EmbyLibrarySensorBase):
    """Sensor for album count.

    Shows the total number of music albums in the library.
    """

    _attr_icon = "mdi:album"
    _attr_translation_key = "album_count"

    def __init__(self, coordinator: EmbyLibraryCoordinator, server_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, server_name)
        self._attr_unique_id = f"{coordinator.server_id}_album_count"

    @property
    def native_value(self) -> int | None:
        """Return the album count."""
        if self.coordinator.data is None:
            return None
        return int(self.coordinator.data.get("album_count", 0))


class EmbyArtistCountSensor(EmbyLibrarySensorBase):
    """Sensor for artist count.

    Shows the total number of music artists in the library.
    """

    _attr_icon = "mdi:account-music"
    _attr_translation_key = "artist_count"

    def __init__(self, coordinator: EmbyLibraryCoordinator, server_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, server_name)
        self._attr_unique_id = f"{coordinator.server_id}_artist_count"

    @property
    def native_value(self) -> int | None:
        """Return the artist count."""
        if self.coordinator.data is None:
            return None
        return int(self.coordinator.data.get("artist_count", 0))


class EmbyPlaylistCountSensor(EmbyLibrarySensorBase):
    """Sensor for playlist count (Phase 17).

    Shows the total number of playlists owned by the user.
    Note: This sensor only shows data when user_id is configured.
    """

    _attr_icon = "mdi:playlist-music"
    _attr_translation_key = "playlist_count"

    def __init__(self, coordinator: EmbyLibraryCoordinator, server_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, server_name)
        self._attr_unique_id = f"{coordinator.server_id}_playlist_count"

    @property
    def native_value(self) -> int | None:
        """Return the playlist count."""
        if self.coordinator.data is None:
            return None
        return int(self.coordinator.data.get("playlist_count", 0))


class EmbyCollectionCountSensor(EmbyLibrarySensorBase):
    """Sensor for collection count (Phase 19).

    Shows the total number of collections (BoxSets) available.
    Note: This sensor only shows data when user_id is configured.
    """

    _attr_icon = "mdi:folder-multiple"
    _attr_translation_key = "collection_count"

    def __init__(self, coordinator: EmbyLibraryCoordinator, server_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, server_name)
        self._attr_unique_id = f"{coordinator.server_id}_collection_count"

    @property
    def native_value(self) -> int | None:
        """Return the collection count."""
        if self.coordinator.data is None:
            return None
        return int(self.coordinator.data.get("collection_count", 0))


# =============================================================================
# Live TV Sensors (Phase 16)
# =============================================================================


class EmbyRecordingCountSensor(EmbyServerSensorBase):
    """Sensor for recording count.

    Shows the total number of recordings in the library.
    """

    _attr_icon = "mdi:record-rec"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "recording_count"

    def __init__(self, coordinator: EmbyServerCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.server_id}_recording_count"

    @property
    def native_value(self) -> int | None:
        """Return the recording count."""
        if self.coordinator.data is None:
            return None
        return int(self.coordinator.data.get("recording_count", 0))


class EmbyActiveRecordingsSensor(EmbyServerSensorBase):
    """Sensor for active recordings count.

    Shows the number of recordings currently in progress.
    """

    _attr_icon = "mdi:record"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "active_recordings"

    def __init__(self, coordinator: EmbyServerCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.server_id}_active_recordings"

    @property
    def native_value(self) -> int | None:
        """Return the active recordings count."""
        if self.coordinator.data is None:
            return None
        return int(self.coordinator.data.get("live_tv_active_recordings", 0))


class EmbyScheduledTimerCountSensor(EmbyServerSensorBase):
    """Sensor for scheduled timer count.

    Shows the total number of scheduled recording timers.
    """

    _attr_icon = "mdi:timer"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "scheduled_timer_count"

    def __init__(self, coordinator: EmbyServerCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.server_id}_scheduled_timer_count"

    @property
    def native_value(self) -> int | None:
        """Return the scheduled timer count."""
        if self.coordinator.data is None:
            return None
        return int(self.coordinator.data.get("scheduled_timer_count", 0))


class EmbySeriesTimerCountSensor(EmbyServerSensorBase):
    """Sensor for series timer count.

    Shows the total number of series recording timers.
    """

    _attr_icon = "mdi:timer-sync"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "series_timer_count"

    def __init__(self, coordinator: EmbyServerCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.server_id}_series_timer_count"

    @property
    def native_value(self) -> int | None:
        """Return the series timer count."""
        if self.coordinator.data is None:
            return None
        return int(self.coordinator.data.get("series_timer_count", 0))


# =============================================================================
# Activity & Device Sensors (Phase 18)
# =============================================================================


class EmbyLastActivitySensor(EmbyServerSensorBase):
    """Sensor for last activity timestamp.

    Shows when the most recent activity occurred on the server.
    The state is a timestamp, with extra attributes showing activity details.
    """

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:history"
    _attr_translation_key = "last_activity"

    def __init__(self, coordinator: EmbyServerCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.server_id}_last_activity"

    @property
    def native_value(self) -> datetime | None:
        """Return the timestamp of the most recent activity."""
        if self.coordinator.data is None:
            return None

        activities = self.coordinator.data.get("recent_activities", [])
        if not activities:
            return None

        # Parse the ISO 8601 timestamp from the most recent activity
        date_str = activities[0].get("Date")
        if not date_str:
            return None

        try:
            # Handle Emby's timestamp format with 7-digit microseconds
            # Remove trailing zeros beyond 6 digits for standard parsing
            if "." in date_str:
                main_part, frac_and_tz = date_str.split(".", 1)
                # Find where the fractional part ends (Z or +/-)
                for i, char in enumerate(frac_and_tz):
                    if char in "Z+-":
                        frac = frac_and_tz[:i][:6]  # Keep max 6 digits
                        tz = frac_and_tz[i:]
                        date_str = f"{main_part}.{frac}{tz}"
                        break
            return datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            return None

    @property
    def extra_state_attributes(self) -> dict[str, str | int] | None:
        """Return extra state attributes."""
        if self.coordinator.data is None:
            return None

        activities = self.coordinator.data.get("recent_activities", [])
        activity_count = self.coordinator.data.get("activity_count", 0)

        if not activities:
            return {"total_activities": activity_count}

        latest = activities[0]
        return {
            "activity_name": latest.get("Name", "Unknown"),
            "activity_type": latest.get("Type", "Unknown"),
            "severity": latest.get("Severity", "Info"),
            "total_activities": activity_count,
        }


class EmbyConnectedDevicesSensor(EmbyServerSensorBase):
    """Sensor for connected devices count.

    Shows the number of registered devices connected to the server.
    Extra attributes contain a list of all devices with details.
    """

    _attr_icon = "mdi:devices"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "connected_devices"
    # Device list is display-only and volatile; keep it out of recorder history (#368).
    _unrecorded_attributes = frozenset({"devices"})

    def __init__(self, coordinator: EmbyServerCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.server_id}_connected_devices"

    @property
    def native_value(self) -> int | None:
        """Return the number of connected devices."""
        if self.coordinator.data is None:
            return None
        return int(self.coordinator.data.get("device_count", 0))

    @property
    def extra_state_attributes(self) -> dict[str, list[dict[str, str]]] | None:
        """Return extra state attributes with device list."""
        if self.coordinator.data is None:
            return None

        devices = self.coordinator.data.get("devices", [])

        # Transform device data for attributes
        device_list = [
            {
                "name": device.get("Name", "Unknown"),
                "app_name": device.get("AppName", "Unknown"),
                "app_version": device.get("AppVersion", "Unknown"),
                "last_user": device.get("LastUserName", "Unknown"),
                "last_activity": device.get("DateLastActivity", ""),
            }
            for device in devices
        ]

        return {"devices": device_list}


# =============================================================================
# Plugin Sensors (Phase 20)
# =============================================================================


class EmbyPluginCountSensor(EmbyServerSensorBase):
    """Sensor for installed plugins count.

    Shows the number of plugins installed on the Emby server.
    Extra attributes contain a list of all plugins with details.
    """

    _attr_icon = "mdi:puzzle"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "plugins"
    # Plugin list is display-only; keep it out of recorder history (#368).
    _unrecorded_attributes = frozenset({"plugins"})

    def __init__(self, coordinator: EmbyServerCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.server_id}_plugins"

    @property
    def name(self) -> str:
        """Return the name of the sensor."""
        return "Plugins"

    @property
    def native_value(self) -> int:
        """Return the number of installed plugins."""
        if self.coordinator.data is None:
            return 0
        return int(self.coordinator.data.get("plugin_count", 0))

    @property
    def extra_state_attributes(self) -> dict[str, list[dict[str, str]]]:
        """Return extra state attributes with plugin list."""
        if self.coordinator.data is None:
            return {"plugins": []}

        plugins = self.coordinator.data.get("plugins", [])

        # Transform plugin data for attributes
        plugin_list = [
            {
                "name": plugin.get("Name", "Unknown"),
                "version": plugin.get("Version", "Unknown"),
            }
            for plugin in plugins
        ]

        return {"plugins": plugin_list}


class EmbyWatchStatisticsSensor(EmbySessionSensorBase):
    """Sensor for daily watch time statistics.

    Shows the total watch time for today in minutes.
    Uses TOTAL_INCREASING state class for Home Assistant statistics.
    Extra attributes contain active session details.

    Uses session coordinator since playback tracking happens via WebSocket.
    """

    _attr_icon = "mdi:chart-timeline-variant"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = "min"
    _attr_translation_key = "watch_statistics"

    def __init__(self, coordinator: EmbyDataUpdateCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.server_id}_watch_statistics"

    @property
    def native_value(self) -> int:
        """Return the daily watch time in minutes."""
        # Convert seconds to minutes, rounding down
        watch_time: int = self.coordinator.daily_watch_time
        return watch_time // 60

    @property
    def extra_state_attributes(self) -> dict[str, int | list[dict[str, str | int]]]:
        """Return extra state attributes with active session details."""
        sessions = self.coordinator.playback_sessions

        # Transform session data for attributes
        session_list: list[dict[str, str | int]] = [
            {
                "session_id": session_id,
                "item_name": str(session_data.get("item_name", "Unknown")),
                "item_id": str(session_data.get("item_id", "")),
            }
            for session_id, session_data in sessions.items()
        ]

        return {
            "active_sessions_count": len(sessions),
            "active_sessions": session_list,
            "daily_watch_time_seconds": self.coordinator.daily_watch_time,
        }


class EmbyUserWatchStatisticsSensor(EmbySessionSensorBase):
    """Sensor for per-user daily watch time statistics.

    Shows the watch time for a specific user today in minutes.
    Uses TOTAL_INCREASING state class for Home Assistant statistics.

    When connected as admin: creates one sensor per user.
    When connected as specific user: creates sensor for that user only.
    """

    _attr_icon = "mdi:account-clock"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = "min"
    _attr_translation_key = "user_watch_statistics"

    def __init__(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        user_name: str,
    ) -> None:
        """Initialize the per-user watch statistics sensor.

        Args:
            coordinator: Session coordinator with playback tracking.
            user_id: The Emby user ID to track.
            user_name: The user name for display.
        """
        super().__init__(coordinator)
        self._user_id = user_id
        self._user_name = user_name
        self._attr_unique_id = f"{coordinator.server_id}_{user_id}_watch_statistics"
        self._attr_name = f"{user_name} Watch Time"

    @property
    def native_value(self) -> int:
        """Return the user's watch time today in minutes."""
        watch_time_seconds: int = self.coordinator.get_user_watch_time(self._user_id)
        return watch_time_seconds // 60

    @property
    def extra_state_attributes(self) -> dict[str, str | int]:
        """Return extra state attributes."""
        return {
            "user_id": self._user_id,
            "daily_watch_time_seconds": self.coordinator.get_user_watch_time(self._user_id),
        }


__all__ = [
    "EmbyActiveRecordingsSensor",
    "EmbyActiveSessionsSensor",
    "EmbyAlbumCountSensor",
    "EmbyArtistCountSensor",
    "EmbyCollectionCountSensor",
    "EmbyConnectedDevicesSensor",
    "EmbyEpisodeCountSensor",
    "EmbyLastActivitySensor",
    "EmbyMovieCountSensor",
    "EmbyPlayingSessionsSensor",
    "EmbyPlaylistCountSensor",
    "EmbyPluginCountSensor",
    "EmbyRecordingCountSensor",
    "EmbyRunningTasksSensor",
    "EmbyScheduledTimerCountSensor",
    "EmbySeriesCountSensor",
    "EmbySeriesTimerCountSensor",
    "EmbySongCountSensor",
    "EmbyUserWatchStatisticsSensor",
    "EmbyVersionSensor",
    "EmbyWatchStatisticsSensor",
    "async_setup_entry",
]
