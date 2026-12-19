"""Data update coordinator for discovery sensors (Phase 15).

Includes caching to reduce redundant API calls (Issue #288).
"""

from __future__ import annotations

import asyncio
import copy
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, TypedDict, cast

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .cache import BrowseCache
from .const import (
    DEFAULT_DISCOVERY_SCAN_INTERVAL,
    DISCOVERY_CACHE_TTL,
    DOMAIN,
    LatestMediaItem,
    NextUpItem,
    ResumableItem,
    SuggestionItem,
)
from .exceptions import EmbyConnectionError, EmbyError, EmbyServerError
from .families import DiscoveryFamily
from .image_proxy import async_sign_image_path

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .api import EmbyClient
    from .const import EmbyConfigEntry

_LOGGER = logging.getLogger(__name__)

DISCOVERY_REQUEST_LIMIT = 8

# Typed empty defaults for skipped families (#366). Explicit types let mypy
# infer each section's element type rather than resolving a bare ``[]`` to Never.
_EMPTY_NEXT_UP: list[NextUpItem] = []
_EMPTY_RESUMABLE: list[ResumableItem] = []
_EMPTY_LATEST: list[LatestMediaItem] = []
_EMPTY_SUGGESTIONS: list[SuggestionItem] = []


class EmbyUserCounts(TypedDict):
    """Type definition for user-specific item counts.

    Contains counts of items for a specific user:
    - favorites_count: Number of favorited items
    - played_count: Number of watched/played items
    - resumable_count: Number of in-progress items
    - playlist_count: Number of user's playlists
    """

    favorites_count: int
    played_count: int
    resumable_count: int
    playlist_count: int


class EmbyDiscoveryData(TypedDict):
    """Type definition for discovery coordinator data.

    Contains all discovery data fetched for a user:
    - next_up: Next episodes to watch
    - continue_watching: Partially watched items
    - recently_added: Recently added content
    - suggestions: Personalized recommendations
    - user_counts: User-specific item counts
    """

    next_up: list[NextUpItem]
    continue_watching: list[ResumableItem]
    recently_added: list[LatestMediaItem]
    suggestions: list[SuggestionItem]
    user_counts: EmbyUserCounts


class EmbyDiscoveryCoordinator(DataUpdateCoordinator[EmbyDiscoveryData]):
    """Coordinator for fetching discovery data (Next Up, Continue Watching, etc.).

    Polls discovery information every 15 minutes (configurable) including:
    - Next Up episodes for TV series in progress
    - Continue Watching (resumable items)
    - Recently Added content
    - Personalized suggestions

    Implements caching to reduce redundant API calls. Cache is invalidated on:
    - UserDataChanged WebSocket event (user watched/favorited something)
    - PlaybackStopped WebSocket event (user finished watching)
    - LibraryChanged WebSocket event (new content added)

    This coordinator requires a user_id to fetch user-specific content.

    Attributes:
        client: The Emby API client instance.
        server_id: The Emby server ID.
        config_entry: Config entry for reading options.
        user_id: The user ID for user-specific discovery data.
        user_name: The user name for display purposes.
    """

    client: EmbyClient
    server_id: str
    config_entry: EmbyConfigEntry
    _user_id: str
    _user_name: str
    _discovery_cache: BrowseCache

    def __init__(
        self,
        hass: HomeAssistant,
        client: EmbyClient,
        server_id: str,
        config_entry: EmbyConfigEntry,
        user_id: str,
        scan_interval: int = DEFAULT_DISCOVERY_SCAN_INTERVAL,
        user_name: str | None = None,
        families: frozenset[DiscoveryFamily] | None = None,
        *,
        request_slots: asyncio.Semaphore | None = None,
    ) -> None:
        """Initialize the discovery coordinator.

        Args:
            hass: Home Assistant instance.
            client: Emby API client.
            server_id: Unique server identifier.
            config_entry: Config entry for reading options.
            user_id: User ID for user-specific discovery data.
            scan_interval: Polling interval in seconds (default: 900 = 15 min).
            user_name: Optional user name for display purposes.
            families: Optional families to fetch for this user. None fetches
                every family. Families with no enabled consumer are skipped (#366).
            request_slots: Shared request budget for all users of the entry.
        """
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{server_id}_discovery_{user_id}",
            update_interval=timedelta(seconds=scan_interval),
            always_update=False,
        )
        self.client = client
        self.server_id = server_id
        self.config_entry = config_entry
        self._user_id = user_id
        self._user_name = user_name or user_id
        # Initialize discovery cache with configurable TTL (default 30 minutes)
        self._discovery_cache = BrowseCache(ttl_seconds=float(DISCOVERY_CACHE_TTL))
        self._discovery_generation: int = 0
        self._discovery_refresh_lock: asyncio.Lock = asyncio.Lock()
        self._request_slots = (
            request_slots
            if request_slots is not None
            else asyncio.Semaphore(DISCOVERY_REQUEST_LIMIT)
        )
        self.families = families if families is not None else frozenset(DiscoveryFamily)

    @property
    def user_id(self) -> str:
        """Return the configured user ID."""
        return self._user_id

    @property
    def user_name(self) -> str:
        """Return the user name for display purposes."""
        return self._user_name

    def get_image_url(
        self,
        item_id: str,
        image_type: str = "Primary",
        max_width: int | None = None,
        max_height: int | None = None,
        tag: str | None = None,
    ) -> str:
        """Return an HA-signed proxy path for an item image without a server key."""
        params: dict[str, str] = {}
        if tag is not None:
            params["tag"] = tag
        if max_width is not None:
            params["maxWidth"] = str(max_width)
        if max_height is not None:
            params["maxHeight"] = str(max_height)
        return async_sign_image_path(self.hass, self.server_id, item_id, image_type, params)

    def get_cache_stats(self) -> dict[str, int]:
        """Get cache statistics for diagnostics.

        Returns:
            Dictionary with hits, misses, and current entry count.
        """
        return self._discovery_cache.get_stats()

    def invalidate_cache_for_user(self, user_id: str) -> None:
        """Invalidate cache for a specific user.

        Called when UserDataChanged WebSocket event is received for this user.

        Args:
            user_id: The user ID whose cache should be invalidated.
        """
        if user_id == self._user_id:
            _LOGGER.debug(
                "Invalidating discovery cache for user %s (UserDataChanged)",
                user_id,
            )
            self._invalidate_discovery_cache()

    def on_playback_stopped(self, user_id: str) -> None:
        """Handle PlaybackStopped event for cache invalidation.

        Called when user stops playback - their discovery data may have changed.

        Args:
            user_id: The user ID who stopped playback.
        """
        if user_id == self._user_id:
            _LOGGER.debug(
                "Invalidating discovery cache for user %s (PlaybackStopped)",
                user_id,
            )
            self._invalidate_discovery_cache()

    def on_library_changed(self) -> None:
        """Handle LibraryChanged event for cache invalidation.

        Called when library content changes - discovery data may be stale.
        """
        _LOGGER.debug(
            "Invalidating discovery cache for user %s (LibraryChanged)",
            self._user_id,
        )
        self._invalidate_discovery_cache()

    def _invalidate_discovery_cache(self) -> None:
        """Keep any load already in progress from putting stale data back."""
        self._discovery_generation += 1
        self._discovery_cache.clear()

    async def async_shutdown(self) -> None:
        """Clear cached data and prevent an active load from rearming the poll."""
        await super().async_shutdown()
        # HA cancels the existing timer in async_shutdown, but a refresh already
        # in progress still tries to schedule the next poll when it finishes.
        self.update_interval = None  # type: ignore[misc]
        self._discovery_cache.clear()

    @callback
    def async_update_listeners(self) -> None:
        """Do not notify sensors about a refresh completed during shutdown."""
        # HA can notify listeners of a failed update even when data is unchanged.
        if not self._shutdown_requested:
            super().async_update_listeners()

    @staticmethod
    def _section[T](result: T | BaseException | None, default: T) -> T:
        """Return a section's value, or the default when it failed with a server error."""
        if result is None or isinstance(result, BaseException):
            return copy.copy(default)
        return result

    async def async_force_refresh(self) -> EmbyDiscoveryData:
        """Force a refresh of discovery data, bypassing cache.

        Wait for any in-flight discovery load before fetching from the API.

        Returns:
            The latest discovery snapshot fetched from the API.

        Raises:
            UpdateFailed: If the coordinator has shut down or fetching fails.
        """
        _LOGGER.debug("Force refreshing discovery data for user %s", self._user_id)
        return await self._async_load_discovery(bypass_cache=True)

    async def _async_update_data(self) -> EmbyDiscoveryData:
        """Fetch discovery data from Emby server.

        Uses caching to avoid redundant API calls. Cache is checked first,
        and only fetches from API on cache miss or when bypassing cache.

        Uses asyncio.gather() to fetch all data in parallel for improved performance.

        Returns:
            Discovery data including next up, continue watching,
            recently added, suggestions, and user-specific counts.

        Raises:
            UpdateFailed: If fetching data fails.
        """
        return await self._async_load_discovery()

    async def _async_load_discovery(self, *, bypass_cache: bool = False) -> EmbyDiscoveryData:
        """Serialize loads and retry a snapshot invalidated during I/O once.

        If another invalidation arrives during the retry, the coordinator may
        publish that second snapshot to keep entities available. It is never
        cached: the next poll fetches again and caches only fresh, successful
        sections. This avoids a retry storm when events keep arriving.
        """
        async with self._discovery_refresh_lock:
            return await self._async_load_discovery_locked(bypass_cache=bypass_cache)

    async def _async_load_discovery_locked(self, *, bypass_cache: bool) -> EmbyDiscoveryData:
        """Read or fill the cache without letting an older load overwrite it."""
        self._check_discovery_active()

        generation = self._discovery_generation
        data = await self._async_fetch_discovery(generation, bypass_cache=bypass_cache)
        if generation != self._discovery_generation:
            # Events before this point need only one fresh snapshot. If more
            # events arrive during the retry, leave the cache empty for the next
            # poll rather than prolonging this refresh without bound.
            data = await self._async_fetch_discovery(self._discovery_generation, bypass_cache=True)
        return data

    def _check_discovery_active(self) -> None:
        """Do not start or publish a snapshot after shutdown."""
        if self._shutdown_requested:
            raise UpdateFailed("Discovery coordinator has shut down")

    async def _async_fetch_discovery(
        self, generation: int, *, bypass_cache: bool
    ) -> EmbyDiscoveryData:
        """Read each enabled leaf from its own TTL cache or the entry's API budget."""
        requested: set[str] = set()
        fetched: dict[str, object] = {}

        async def section[T](
            family: DiscoveryFamily, key: str, fetch: Callable[[], Awaitable[T]]
        ) -> T | Exception | None:
            if family not in self.families:
                return None
            if not bypass_cache:
                cached = self._discovery_cache.get(key)
                if cached is not None:
                    # Each key has exactly one fetcher and result type.
                    return cast("T", cached)
            async with self._request_slots:
                try:
                    self._check_discovery_active()
                    requested.add(key)
                    value = await fetch()
                except Exception as err:
                    return err
                fetched[key] = value
                return value

        try:
            async with asyncio.TaskGroup() as tasks:
                next_up = tasks.create_task(
                    section(
                        DiscoveryFamily.NEXT_UP,
                        "next_up",
                        lambda: self.client.async_get_next_up(user_id=self._user_id),
                    )
                )
                continuing = tasks.create_task(
                    section(
                        DiscoveryFamily.CONTINUE_WATCHING,
                        "continue_watching",
                        lambda: self.client.async_get_resumable_items(user_id=self._user_id),
                    )
                )
                latest = tasks.create_task(
                    section(
                        DiscoveryFamily.RECENTLY_ADDED,
                        "recently_added",
                        lambda: self.client.async_get_latest_media(user_id=self._user_id),
                    )
                )
                suggestions = tasks.create_task(
                    section(
                        DiscoveryFamily.SUGGESTIONS,
                        "suggestions",
                        lambda: self.client.async_get_suggestions(user_id=self._user_id),
                    )
                )
                favorites = tasks.create_task(
                    section(
                        DiscoveryFamily.USER_COUNTS,
                        "favorites_count",
                        lambda: self.client.async_get_user_item_count(
                            user_id=self._user_id, filters="IsFavorite"
                        ),
                    )
                )
                played = tasks.create_task(
                    section(
                        DiscoveryFamily.USER_COUNTS,
                        "played_count",
                        lambda: self.client.async_get_user_item_count(
                            user_id=self._user_id, filters="IsPlayed"
                        ),
                    )
                )
                resumable = tasks.create_task(
                    section(
                        DiscoveryFamily.USER_COUNTS,
                        "resumable_count",
                        lambda: self.client.async_get_user_item_count(
                            user_id=self._user_id, filters="IsResumable"
                        ),
                    )
                )
                playlists = tasks.create_task(
                    section(
                        DiscoveryFamily.USER_COUNTS,
                        "playlist_count",
                        lambda: self.client.async_get_playlist_count(user_id=self._user_id),
                    )
                )
            self._check_discovery_active()

            connection_error: EmbyConnectionError | None = None
            for task in (
                next_up,
                continuing,
                latest,
                suggestions,
                favorites,
                played,
                resumable,
                playlists,
            ):
                result = task.result()
                if isinstance(result, EmbyConnectionError):
                    connection_error = result
                    _LOGGER.debug(
                        "Discovery request failed for user %s: %s", self._user_name, result
                    )
                elif isinstance(result, EmbyServerError):
                    _LOGGER.warning(
                        "Discovery section unavailable for user %s (server error): %s",
                        self._user_name,
                        result,
                    )
                elif isinstance(result, BaseException):
                    raise result

            if generation == self._discovery_generation:
                for key in requested - fetched.keys():
                    self._discovery_cache.delete(key)
                for key, value in fetched.items():
                    self._discovery_cache.set(key, value)

            # A cache hit is not evidence that Emby is reachable. If no new
            # request succeeded, surface the connection error without dropping
            # fresh cached siblings or forcing them to be fetched again.
            if connection_error is not None and not fetched:
                raise connection_error

            return EmbyDiscoveryData(
                next_up=self._section(next_up.result(), _EMPTY_NEXT_UP),
                continue_watching=self._section(continuing.result(), _EMPTY_RESUMABLE),
                recently_added=self._section(latest.result(), _EMPTY_LATEST),
                suggestions=self._section(suggestions.result(), _EMPTY_SUGGESTIONS),
                user_counts=EmbyUserCounts(
                    favorites_count=self._section(favorites.result(), 0),
                    played_count=self._section(played.result(), 0),
                    resumable_count=self._section(resumable.result(), 0),
                    playlist_count=self._section(playlists.result(), 0),
                ),
            )
        except EmbyConnectionError as err:
            raise UpdateFailed(f"Failed to connect to Emby server: {err}") from err
        except EmbyError as err:
            raise UpdateFailed(f"Error fetching discovery data: {err}") from err


__all__ = [
    "EmbyDiscoveryCoordinator",
    "EmbyDiscoveryData",
    "EmbyUserCounts",
]
