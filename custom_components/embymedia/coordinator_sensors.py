"""Data update coordinators for sensor platform."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, TypedDict

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .async_helpers import async_join_tasks
from .const import (
    CONF_LIBRARY_SCAN_INTERVAL,
    CONF_SERVER_SCAN_INTERVAL,
    DEFAULT_LIBRARY_SCAN_INTERVAL,
    DEFAULT_SERVER_SCAN_INTERVAL,
    DOMAIN,
    EmbyActivityLogEntry,
    EmbyDeviceInfo,
    EmbyItemCounts,
    EmbyPlugin,
    EmbyScheduledTask,
    EmbyServerInfo,
)
from .exceptions import EmbyConnectionError, EmbyError
from .families import ServerFamily

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sized

    from .api import EmbyClient
    from .const import EmbyConfigEntry

_LOGGER = logging.getLogger(__name__)

# Extended polling interval for library when WebSocket is active (#289)
# When WebSocket handles LibraryChanged events, we can poll less frequently
# 6 hours = 21600 seconds (WebSocket will trigger immediate refresh on changes)
WEBSOCKET_LIBRARY_SCAN_INTERVAL = 21600


class EmbyServerData(TypedDict, total=False):
    """Type definition for server coordinator data."""

    # Required fields
    server_version: str
    has_pending_restart: bool
    has_update_available: bool
    scheduled_tasks: list[EmbyScheduledTask]
    running_tasks_count: int
    library_scan_active: bool
    library_scan_progress: float | None

    # Live TV fields (Phase 16)
    live_tv_enabled: bool
    live_tv_tuner_count: int
    live_tv_active_recordings: int
    recording_count: int
    scheduled_timer_count: int
    series_timer_count: int

    # Activity log fields (Phase 18)
    recent_activities: list[EmbyActivityLogEntry]
    activity_count: int

    # Device fields (Phase 18)
    devices: list[EmbyDeviceInfo]
    device_count: int

    # Plugin fields (Phase 20)
    plugins: list[EmbyPlugin]
    plugin_count: int


class EmbyLibraryData(TypedDict, total=False):
    """Type definition for library coordinator data.

    Note: User-specific fields are optional (only present when user_id configured).
    """

    # Item counts
    movie_count: int
    series_count: int
    episode_count: int
    artist_count: int
    album_count: int
    song_count: int

    # User-specific counts (optional)
    user_favorites_count: int
    user_played_count: int
    user_resumable_count: int

    # Playlist count (Phase 17 - requires user_id)
    playlist_count: int

    # Collection count (Phase 19 - requires user_id)
    collection_count: int


async def _empty_tasks() -> list[EmbyScheduledTask]:
    """Return no scheduled tasks for a skipped family (#366)."""
    return []


async def _empty_plugins() -> list[EmbyPlugin]:
    """Return no plugins for a skipped family (#366)."""
    return []


async def _empty_live_tv_task() -> dict[str, bool | int]:
    """Return default Live TV data for a skipped family (#366)."""
    return {
        "live_tv_enabled": False,
        "live_tv_tuner_count": 0,
        "live_tv_active_recordings": 0,
        "recording_count": 0,
        "scheduled_timer_count": 0,
        "series_timer_count": 0,
    }


async def _empty_activity_task() -> dict[str, list[EmbyActivityLogEntry] | int]:
    """Return default activity data for a skipped family (#366)."""
    return {"Items": [], "TotalRecordCount": 0}


async def _empty_devices_task() -> dict[str, list[EmbyDeviceInfo]]:
    """Return default device data for a skipped family (#366)."""
    return {"Items": []}


class EmbyServerCoordinator(DataUpdateCoordinator[EmbyServerData]):
    """Coordinator for fetching server info and scheduled tasks.

    Polls server information every 5 minutes (configurable) including:
    - Server version
    - Pending restart status
    - Update availability
    - Scheduled task status

    Attributes:
        client: The Emby API client instance.
        server_id: The Emby server ID.
        server_name: The Emby server name.
        config_entry: Config entry for reading options.
    """

    client: EmbyClient
    server_id: str
    server_name: str
    config_entry: EmbyConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        client: EmbyClient,
        server_id: str,
        server_name: str,
        config_entry: EmbyConfigEntry,
        scan_interval: int | None = None,
        families: frozenset[ServerFamily] | None = None,
    ) -> None:
        """Initialize the server coordinator.

        Args:
            hass: Home Assistant instance.
            client: Emby API client.
            server_id: Unique server identifier.
            server_name: Human-readable server name.
            config_entry: Config entry for reading options.
            scan_interval: Polling interval in seconds. If None, reads from
                config_entry.options or uses DEFAULT_SERVER_SCAN_INTERVAL.
            families: Optional families to fetch. None fetches every family.
                Families with no enabled consumer are skipped (#366).
        """
        # Read interval from options if not explicitly provided (#292)
        # Use int() to ensure type is int, not int | None from options.get()
        effective_interval: int = (
            scan_interval
            if scan_interval is not None
            else config_entry.options.get(CONF_SERVER_SCAN_INTERVAL) or DEFAULT_SERVER_SCAN_INTERVAL
        )
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{server_id}_server",
            update_interval=timedelta(seconds=effective_interval),
            always_update=False,
        )
        self.client = client
        self.server_id = server_id
        self.server_name = server_name
        self.config_entry = config_entry
        self.families = families if families is not None else frozenset(ServerFamily)
        # Transient /System/Info metadata validated during this setup attempt (#372).
        # Consumed by the first refresh only; released on failure and unload.
        self._pending_server_info: EmbyServerInfo | None = None

    @property
    def has_pending_server_info(self) -> bool:
        """Return True while validated metadata is waiting for the first refresh (#372)."""
        return self._pending_server_info is not None

    def seed_server_info(self, server_info: EmbyServerInfo) -> None:
        """Hand this setup attempt's validated server metadata to the first refresh (#372).

        Args:
            server_info: Payload from the authenticated /System/Info request that
                validated this attempt's credentials and host.
        """
        self._pending_server_info = server_info

    def release_server_info(self) -> None:
        """Drop any unconsumed handed-off metadata so no stale data outlives the attempt."""
        self._pending_server_info = None

    async def _take_server_info(self) -> EmbyServerInfo:
        """Return the seeded metadata once, else fetch fresh /System/Info (#372)."""
        pending = self._pending_server_info
        if pending is not None:
            self._pending_server_info = None
            return pending
        return await self.client.async_get_server_info()

    async def _async_update_data(self) -> EmbyServerData:
        """Fetch server data from Emby server.

        Fetches independent data in parallel.

        Returns:
            Server data including version, restart status, and scheduled tasks.

        Raises:
            UpdateFailed: If fetching data fails.
        """
        try:
            # Optional families with no enabled consumer yield empty defaults (#366).
            metadata = asyncio.create_task(self._take_server_info())
            scheduled = asyncio.create_task(
                self._fetch_scheduled_tasks_safe()
                if ServerFamily.TASKS in self.families
                else _empty_tasks()
            )
            live_tv = asyncio.create_task(
                self._fetch_live_tv_info_safe()
                if ServerFamily.LIVE_TV in self.families
                else _empty_live_tv_task()
            )
            activity = asyncio.create_task(
                self._fetch_activity_log_safe()
                if ServerFamily.ACTIVITY in self.families
                else _empty_activity_task()
            )
            devices_task = asyncio.create_task(
                self._fetch_devices_safe()
                if ServerFamily.DEVICES in self.families
                else _empty_devices_task()
            )
            plugins_task = asyncio.create_task(
                self._fetch_plugins_safe()
                if ServerFamily.PLUGINS in self.families
                else _empty_plugins()
            )
            await async_join_tasks(
                metadata, scheduled, live_tv, activity, devices_task, plugins_task
            )
            server_info = metadata.result()
            tasks = scheduled.result()
            live_tv_data = live_tv.result()
            activity_data = activity.result()
            devices_data = devices_task.result()
            plugins = plugins_task.result()

            # Calculate running tasks and library scan status
            running_tasks = [t for t in tasks if t.get("State") == "Running"]
            running_tasks_count = len(running_tasks)

            # Check for library scan task
            library_scan_active = False
            library_scan_progress: float | None = None
            for task in running_tasks:
                task_key = task.get("Key", "")
                task_name = task.get("Name", "").lower()
                if "library" in task_key.lower() or "scan" in task_name or "refresh" in task_name:
                    library_scan_active = True
                    library_scan_progress = task.get("CurrentProgressPercentage")
                    break

            # Extract Live TV data
            live_tv_enabled = live_tv_data.get("live_tv_enabled", False)
            live_tv_tuner_count = live_tv_data.get("live_tv_tuner_count", 0)
            live_tv_active_recordings = live_tv_data.get("live_tv_active_recordings", 0)
            recording_count = live_tv_data.get("recording_count", 0)
            scheduled_timer_count = live_tv_data.get("scheduled_timer_count", 0)
            series_timer_count = live_tv_data.get("series_timer_count", 0)

            # Extract activity data
            activity_items = activity_data.get("Items", [])
            activity_total = activity_data.get("TotalRecordCount", 0)
            recent_activities: list[EmbyActivityLogEntry] = (
                activity_items if isinstance(activity_items, list) else []
            )
            activity_count: int = activity_total if isinstance(activity_total, int) else 0

            # Extract devices data
            devices: list[EmbyDeviceInfo] = devices_data.get("Items", [])
            device_count = len(devices)

            # Extract plugins data
            plugin_count = len(plugins)

            return EmbyServerData(
                server_version=str(server_info.get("Version", "Unknown")),
                has_pending_restart=bool(server_info.get("HasPendingRestart", False)),
                has_update_available=bool(server_info.get("HasUpdateAvailable", False)),
                scheduled_tasks=tasks,
                running_tasks_count=running_tasks_count,
                library_scan_active=library_scan_active,
                library_scan_progress=library_scan_progress,
                live_tv_enabled=bool(live_tv_enabled),
                live_tv_tuner_count=live_tv_tuner_count,
                live_tv_active_recordings=live_tv_active_recordings,
                recording_count=recording_count,
                scheduled_timer_count=scheduled_timer_count,
                series_timer_count=series_timer_count,
                recent_activities=recent_activities,
                activity_count=activity_count,
                devices=devices,
                device_count=device_count,
                plugins=plugins,
                plugin_count=plugin_count,
            )

        except EmbyConnectionError as err:
            raise UpdateFailed(f"Failed to connect to Emby server: {err}") from err
        except EmbyError as err:
            raise UpdateFailed(f"Error fetching server data: {err}") from err

    async def _fetch_scheduled_tasks_safe(self) -> list[EmbyScheduledTask]:
        """Fetch scheduled tasks with graceful error handling.

        Returns:
            List of scheduled tasks, or empty list on failure.
        """
        try:
            return await self.client.async_get_scheduled_tasks()
        except (EmbyError, TypeError, AttributeError):
            _LOGGER.debug("Could not fetch scheduled tasks")
            return []

    async def _fetch_live_tv_info_safe(self) -> dict[str, bool | int]:
        """Fetch Live TV info with graceful error handling.

        Returns:
            Dictionary with Live TV data, or defaults on failure.
        """
        try:
            live_tv_info = await self.client.async_get_live_tv_info()
            live_tv_enabled = bool(live_tv_info.get("IsEnabled", False))
            live_tv_tuner_count: int = live_tv_info.get("TunerCount", 0)
            live_tv_active_recordings: int = live_tv_info.get("ActiveRecordingCount", 0)

            recording_count = 0
            scheduled_timer_count = 0
            series_timer_count = 0

            # Fetch recording and timer counts if Live TV is enabled
            if live_tv_enabled:
                enabled_users: list[str] = live_tv_info.get("EnabledUsers", [])
                timers = asyncio.create_task(self._count_timers_safe(self.client.async_get_timers))
                series = asyncio.create_task(
                    self._count_timers_safe(self.client.async_get_series_timers)
                )
                recordings = asyncio.create_task(self._count_recordings_safe(enabled_users))
                await async_join_tasks(timers, series, recordings)
                scheduled_timer_count = timers.result()
                series_timer_count = series.result()
                recording_count = recordings.result()

            return {
                "live_tv_enabled": live_tv_enabled,
                "live_tv_tuner_count": live_tv_tuner_count,
                "live_tv_active_recordings": live_tv_active_recordings,
                "recording_count": recording_count,
                "scheduled_timer_count": scheduled_timer_count,
                "series_timer_count": series_timer_count,
            }
        except (EmbyError, TypeError, AttributeError):
            _LOGGER.debug("Could not fetch Live TV info, Live TV may not be configured")
            return {
                "live_tv_enabled": False,
                "live_tv_tuner_count": 0,
                "live_tv_active_recordings": 0,
                "recording_count": 0,
                "scheduled_timer_count": 0,
                "series_timer_count": 0,
            }

    @staticmethod
    async def _count_timers_safe(fetch: Callable[[], Awaitable[Sized]]) -> int:
        """Count one timer family independently of the others."""
        try:
            return len(await fetch())
        except (EmbyError, TypeError, AttributeError):
            return 0

    async def _count_recordings_safe(self, enabled_users: list[str]) -> int:
        """Count recordings only for a configured Live TV user."""
        if not enabled_users:
            return 0
        try:
            return await self.client.async_get_recording_count(user_id=enabled_users[0])
        except (EmbyError, TypeError, AttributeError):
            return 0

    async def _fetch_activity_log_safe(self) -> dict[str, list[EmbyActivityLogEntry] | int]:
        """Fetch activity log with graceful error handling.

        Returns:
            Dictionary with activity log data, or empty defaults on failure.
        """
        try:
            response = await self.client.async_get_activity_log(
                start_index=0,
                limit=20,
            )
            return {
                "Items": response.get("Items", []),
                "TotalRecordCount": response.get("TotalRecordCount", 0),
            }
        except (EmbyError, TypeError, AttributeError):
            _LOGGER.debug("Could not fetch activity log")
            return {"Items": [], "TotalRecordCount": 0}

    async def _fetch_devices_safe(self) -> dict[str, list[EmbyDeviceInfo]]:
        """Fetch devices with graceful error handling.

        Returns:
            Dictionary with devices data, or empty defaults on failure.
        """
        try:
            response = await self.client.async_get_devices()
            return {"Items": response.get("Items", [])}
        except (EmbyError, TypeError, AttributeError):
            _LOGGER.debug("Could not fetch devices")
            return {"Items": []}

    async def _fetch_plugins_safe(self) -> list[EmbyPlugin]:
        """Fetch plugins with graceful error handling.

        Returns:
            List of plugins, or empty list on failure.
        """
        try:
            return await self.client.async_get_plugins()
        except (EmbyError, TypeError, AttributeError):
            _LOGGER.debug("Could not fetch plugins")
            return []


class EmbyLibraryCoordinator(DataUpdateCoordinator[EmbyLibraryData]):
    """Coordinator for fetching library counts and statistics.

    Polls library information every hour (configurable) including:
    - Global media counts (movies, series, episodes, etc.)
    - Virtual folder information
    - User-specific counts (favorites, watched, in-progress)

    Attributes:
        client: The Emby API client instance.
        server_id: The Emby server ID.
        config_entry: Config entry for reading options.
        user_id: Optional user ID for user-specific counts.
    """

    client: EmbyClient
    server_id: str
    config_entry: EmbyConfigEntry
    _user_id: str | None
    _default_scan_interval: int

    def __init__(
        self,
        hass: HomeAssistant,
        client: EmbyClient,
        server_id: str,
        config_entry: EmbyConfigEntry,
        scan_interval: int | None = None,
        user_id: str | None = None,
    ) -> None:
        """Initialize the library coordinator.

        Args:
            hass: Home Assistant instance.
            client: Emby API client.
            server_id: Unique server identifier.
            config_entry: Config entry for reading options.
            scan_interval: Polling interval in seconds. If None, reads from
                config_entry.options or uses DEFAULT_LIBRARY_SCAN_INTERVAL.
            user_id: Optional user ID for user-specific counts.
        """
        # Read interval from options if not explicitly provided (#292)
        # Use explicit type to ensure int, not int | None from options.get()
        effective_interval: int = (
            scan_interval
            if scan_interval is not None
            else config_entry.options.get(CONF_LIBRARY_SCAN_INTERVAL)
            or DEFAULT_LIBRARY_SCAN_INTERVAL
        )
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{server_id}_library",
            update_interval=timedelta(seconds=effective_interval),
            always_update=False,
        )
        self.client = client
        self.server_id = server_id
        self.config_entry = config_entry
        self._user_id = user_id
        self._default_scan_interval = effective_interval
        self._websocket_active = False

    @property
    def user_id(self) -> str | None:
        """Return the configured user ID."""
        return self._user_id

    @property
    def websocket_active(self) -> bool:
        """Return whether WebSocket is currently active.

        When WebSocket is active, LibraryChanged events trigger immediate
        refreshes, so polling interval is extended to reduce API calls.
        """
        return self._websocket_active

    def set_websocket_active(self, *, active: bool) -> None:
        """Set WebSocket active status and adjust polling interval.

        When WebSocket is active, LibraryChanged events will trigger
        immediate library refreshes, so we can extend the polling interval
        from 1 hour to 6 hours as a fallback safety net.

        When WebSocket is inactive, we return to the default 1-hour
        polling interval to ensure library data stays current.

        Args:
            active: True if WebSocket connection is active.
        """
        previous_interval = self.update_interval
        self._websocket_active = active
        if active:
            # Extend polling interval when WebSocket handles real-time updates
            self.update_interval = timedelta(seconds=WEBSOCKET_LIBRARY_SCAN_INTERVAL)  # type: ignore[misc]
            _LOGGER.debug(
                "WebSocket active: extended library polling to %s seconds",
                WEBSOCKET_LIBRARY_SCAN_INTERVAL,
            )
        else:
            # Return to default interval when WebSocket is unavailable
            self.update_interval = timedelta(seconds=self._default_scan_interval)  # type: ignore[misc]
            _LOGGER.debug(
                "WebSocket inactive: restored library polling to %s seconds",
                self._default_scan_interval,
            )
        # Core does not re-arm the existing timer when update_interval changes.
        # Leave an already-correct timer alone on repeated status notifications.
        if self._listeners and (
            previous_interval != self.update_interval or self._unsub_refresh is None
        ):
            self._schedule_refresh()

    @callback
    def _schedule_refresh(self) -> None:
        """Do not re-arm polling when an outstanding refresh finishes after unload."""
        if not self._shutdown_requested:
            super()._schedule_refresh()

    async def _async_update_data(self) -> EmbyLibraryData:
        """Fetch library data from Emby server.

        Fetches independent counts in parallel.

        Returns:
            Library data including item counts.

        Raises:
            UpdateFailed: If fetching data fails.
        """
        try:
            if self._user_id:
                # Fetch eight independent counts when a user is configured.
                base = asyncio.create_task(self._fetch_base_data())
                user = asyncio.create_task(self._fetch_user_data(self._user_id))
                await async_join_tasks(base, user)
                counts, artist_count, boxset_count = base.result()
                (
                    favorites_count,
                    played_count,
                    resumable_count,
                    playlist_count,
                    user_collection_count,
                ) = user.result()

                # Use boxset_count from API, but if user has collections use that count
                # (user collections may differ from global count)
                final_collection_count = (
                    user_collection_count if user_collection_count else boxset_count
                )

                return EmbyLibraryData(
                    movie_count=counts.get("MovieCount", 0),
                    series_count=counts.get("SeriesCount", 0),
                    episode_count=counts.get("EpisodeCount", 0),
                    artist_count=artist_count,
                    album_count=counts.get("AlbumCount", 0),
                    song_count=counts.get("SongCount", 0),
                    user_favorites_count=favorites_count,
                    user_played_count=played_count,
                    user_resumable_count=resumable_count,
                    playlist_count=playlist_count,
                    collection_count=final_collection_count,
                )
            else:
                counts, artist_count, boxset_count = await self._fetch_base_data()

                return EmbyLibraryData(
                    movie_count=counts.get("MovieCount", 0),
                    series_count=counts.get("SeriesCount", 0),
                    episode_count=counts.get("EpisodeCount", 0),
                    artist_count=artist_count,
                    album_count=counts.get("AlbumCount", 0),
                    song_count=counts.get("SongCount", 0),
                    collection_count=boxset_count,
                )

        except EmbyConnectionError as err:
            raise UpdateFailed(f"Failed to connect to Emby server: {err}") from err
        except EmbyError as err:
            raise UpdateFailed(f"Error fetching library data: {err}") from err

    async def _fetch_base_data(
        self,
    ) -> tuple[EmbyItemCounts, int, int]:
        """Fetch base library data in parallel.

        Note: Artist count and BoxSet count are fetched separately because the
        /Items/Counts endpoint has known Emby bugs where ArtistCount and
        BoxSetCount always return 0.

        See: https://emby.media/community/index.php?/topic/98298-boxset-count-now-broken-in-http-api/

        Returns:
            Tuple of (item counts, artist count, boxset count).
        """
        counts = asyncio.create_task(self.client.async_get_item_counts())
        artists = asyncio.create_task(self.client.async_get_artist_count())
        boxsets = asyncio.create_task(self.client.async_get_boxset_count())
        await async_join_tasks(counts, artists, boxsets)
        return counts.result(), artists.result(), boxsets.result()

    async def _fetch_user_data(
        self,
        user_id: str,
    ) -> tuple[int, int, int, int, int]:
        """Fetch user-specific library data in parallel (#367).

        Playlist and collection counts use TotalRecordCount, not the list.

        Args:
            user_id: The user ID to fetch data for.

        Returns:
            Tuple of (favorites_count, played_count, resumable_count,
            playlist_count, collection_count).
        """
        favorites = asyncio.create_task(
            self.client.async_get_user_item_count(
                user_id=user_id,
                filters="IsFavorite",
            )
        )
        played = asyncio.create_task(
            self.client.async_get_user_item_count(
                user_id=user_id,
                filters="IsPlayed",
            )
        )
        resumable = asyncio.create_task(
            self.client.async_get_user_item_count(
                user_id=user_id,
                filters="IsResumable",
            )
        )
        playlists = asyncio.create_task(self.client.async_get_playlist_count(user_id=user_id))
        collections = asyncio.create_task(self.client.async_get_collection_count(user_id=user_id))
        await async_join_tasks(favorites, played, resumable, playlists, collections)
        return (
            favorites.result(),
            played.result(),
            resumable.result(),
            playlists.result(),
            collections.result(),
        )


__all__ = [
    "WEBSOCKET_LIBRARY_SCAN_INTERVAL",
    "EmbyLibraryCoordinator",
    "EmbyLibraryData",
    "EmbyServerCoordinator",
    "EmbyServerData",
]
