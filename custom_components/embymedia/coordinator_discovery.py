"""Data update coordinator for discovery sensors (Phase 15).

Includes caching to reduce redundant API calls (Issue #288).
"""

from __future__ import annotations

import asyncio
import copy
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, TypedDict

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
    UserCountsResult,
)
from .exceptions import EmbyConnectionError, EmbyError, EmbyServerError
from .families import DiscoveryFamily
from .image_proxy import async_sign_image_path

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .api import EmbyClient
    from .const import EmbyConfigEntry

_LOGGER = logging.getLogger(__name__)

# Typed empty defaults for skipped families (#366). Explicit types let mypy
# infer each section's element type rather than resolving a bare ``[]`` to Never.
_EMPTY_NEXT_UP: list[NextUpItem] = []
_EMPTY_RESUMABLE: list[ResumableItem] = []
_EMPTY_LATEST: list[LatestMediaItem] = []
_EMPTY_SUGGESTIONS: list[SuggestionItem] = []
_EMPTY_USER_COUNTS: UserCountsResult = UserCountsResult(
    favorites_count=0,
    played_count=0,
    resumable_count=0,
    playlist_count=0,
)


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

    async def _fetch_or_skip[T](
        self,
        family: DiscoveryFamily,
        fetch: Callable[[], Awaitable[T]],
        empty: T,
    ) -> T:
        """Run a family's fetch only when it has an enabled consumer (#366).

        Args:
            family: The family this fetch serves.
            fetch: Zero-argument coroutine factory for the family's data.
            empty: Value returned without fetching when no consumer is enabled.

        Returns:
            The fetched data, or ``empty`` when the family is skipped.
        """
        if family not in self.families:
            return copy.copy(empty)
        return await fetch()

    @staticmethod
    def _section[T](result: T | BaseException, default: T) -> T:
        """Return a section's value, or the default when it failed with a server error."""
        if isinstance(result, BaseException):
            return default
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
        cached: the next poll fetches again and only caches a fresh, complete
        result. This avoids a retry storm when events keep arriving.
        """
        async with self._discovery_refresh_lock:
            return await self._async_load_discovery_locked(bypass_cache=bypass_cache)

    async def _async_load_discovery_locked(self, *, bypass_cache: bool) -> EmbyDiscoveryData:
        """Read or fill the cache without letting an older load overwrite it."""
        self._check_discovery_active()

        cache_key = f"discovery_{self._user_id}"

        # Check cache first (unless bypassing)
        if not bypass_cache:
            cached_data = self._discovery_cache.get(cache_key)
            if cached_data is not None:
                _LOGGER.debug(
                    "Discovery cache hit for user %s",
                    self._user_id,
                )
                return cached_data  # type: ignore[return-value]

        _LOGGER.debug(
            "Discovery cache miss for user %s - fetching from API",
            self._user_id,
        )

        generation = self._discovery_generation
        data, degraded = await self._async_fetch_discovery()
        if generation != self._discovery_generation:
            # Events before this point need only one fresh snapshot. If more
            # events arrive during the retry, leave the cache empty for the next
            # poll rather than prolonging this refresh without bound.
            generation = self._discovery_generation
            data, degraded = await self._async_fetch_discovery()

        # Do not cache a partial or invalidated result.
        if not degraded and generation == self._discovery_generation:
            self._discovery_cache.set(cache_key, data)
        return data

    def _check_discovery_active(self) -> None:
        """Do not start or publish a snapshot after shutdown."""
        if self._shutdown_requested:
            raise UpdateFailed("Discovery coordinator has shut down")

    async def _async_fetch_discovery(self) -> tuple[EmbyDiscoveryData, bool]:
        """Fetch one snapshot and indicate whether a section failed."""
        try:
            # Fetch all discovery sections in parallel. A server error (HTTP 5xx)
            # on one section (seen on Emby 4.9.x for Suggestions and some item
            # count queries, #332) must not fail the whole refresh, so each
            # section is gathered with return_exceptions and a failed section
            # degrades to empty data. Connection and other errors stay fatal.
            # Families with no enabled consumer are not fetched; they resolve to
            # the same empty defaults used for a degraded section (#366).
            results: tuple[
                list[NextUpItem] | BaseException,
                list[ResumableItem] | BaseException,
                list[LatestMediaItem] | BaseException,
                list[SuggestionItem] | BaseException,
                UserCountsResult | BaseException,
            ] = await asyncio.gather(
                self._fetch_or_skip(
                    DiscoveryFamily.NEXT_UP,
                    lambda: self.client.async_get_next_up(user_id=self._user_id),
                    _EMPTY_NEXT_UP,
                ),
                self._fetch_or_skip(
                    DiscoveryFamily.CONTINUE_WATCHING,
                    lambda: self.client.async_get_resumable_items(user_id=self._user_id),
                    _EMPTY_RESUMABLE,
                ),
                self._fetch_or_skip(
                    DiscoveryFamily.RECENTLY_ADDED,
                    lambda: self.client.async_get_latest_media(user_id=self._user_id),
                    _EMPTY_LATEST,
                ),
                self._fetch_or_skip(
                    DiscoveryFamily.SUGGESTIONS,
                    lambda: self.client.async_get_suggestions(user_id=self._user_id),
                    _EMPTY_SUGGESTIONS,
                ),
                self._fetch_or_skip(
                    DiscoveryFamily.USER_COUNTS,
                    lambda: self.client.async_get_all_user_counts(user_id=self._user_id),
                    _EMPTY_USER_COUNTS,
                ),
                return_exceptions=True,
            )
            self._check_discovery_active()

            degraded = False
            for result in results:
                if isinstance(result, EmbyServerError):
                    degraded = True
                    _LOGGER.warning(
                        "Discovery section unavailable for user %s (server error): %s",
                        self._user_name,
                        result,
                    )
                elif isinstance(result, BaseException):
                    raise result

            next_up = self._section(results[0], [])
            continue_watching = self._section(results[1], [])
            recently_added = self._section(results[2], [])
            suggestions = self._section(results[3], [])
            user_counts_result = self._section(
                results[4],
                UserCountsResult(
                    favorites_count=0,
                    played_count=0,
                    resumable_count=0,
                    playlist_count=0,
                ),
            )

            user_counts = EmbyUserCounts(
                favorites_count=user_counts_result["favorites_count"],
                played_count=user_counts_result["played_count"],
                resumable_count=user_counts_result["resumable_count"],
                playlist_count=user_counts_result["playlist_count"],
            )

            data = EmbyDiscoveryData(
                next_up=next_up,
                continue_watching=continue_watching,
                recently_added=recently_added,
                suggestions=suggestions,
                user_counts=user_counts,
            )

            return data, degraded

        except EmbyConnectionError as err:
            raise UpdateFailed(f"Failed to connect to Emby server: {err}") from err
        except EmbyError as err:
            raise UpdateFailed(f"Error fetching discovery data: {err}") from err


__all__ = [
    "EmbyDiscoveryCoordinator",
    "EmbyDiscoveryData",
    "EmbyUserCounts",
]
