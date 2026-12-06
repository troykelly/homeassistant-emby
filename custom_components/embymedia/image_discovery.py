"""Discovery image entities for Emby integration (Phase 15).

Provides ImageEntity instances for discovery sensors, showing cover art
for the first/featured item in each discovery category.
"""

from __future__ import annotations

import logging
from http import HTTPStatus
from typing import TYPE_CHECKING

import aiohttp
from homeassistant.components.image import ImageEntity
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, HEADER_AUTHORIZATION
from .coordinator_discovery import EmbyDiscoveryCoordinator
from .image_cache import (
    ARTWORK_CACHE_MAX_ENTRY_BYTES,
    ArtworkKey,
    ArtworkOutcome,
    get_artwork_cache,
)
from .image_proxy import (
    BROWSE_THUMBNAIL_MAX_HEIGHT,
    BROWSE_THUMBNAIL_MAX_WIDTH,
    ERROR_BODY_READ_LIMIT,
    IMAGE_FETCH_TIMEOUT,
)

if TYPE_CHECKING:
    from typing import Any

    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


# =============================================================================
# Base Class for Discovery Images
# =============================================================================


class EmbyDiscoveryImageBase(
    CoordinatorEntity[EmbyDiscoveryCoordinator],
    ImageEntity,
):
    """Base class for Emby discovery image entities.

    Shows the cover art for the first item in a discovery category.
    Fetches images directly from Emby server using the coordinator's client.
    """

    _attr_has_entity_name = True
    _discovery_key: str = ""  # Override in subclasses

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: EmbyDiscoveryCoordinator,
        server_name: str,
    ) -> None:
        """Initialize the discovery image entity.

        Args:
            hass: Home Assistant instance.
            coordinator: The discovery data coordinator.
            server_name: The server name for device info.
        """
        CoordinatorEntity.__init__(self, coordinator)
        ImageEntity.__init__(self, hass)
        # Owner of the artwork cache: the instance this entity was built for (#374).
        self._cache_hass = hass
        self._server_name = server_name
        self._current_image_id: str | None = None
        self._current_image_tag: str | None = None
        self._update_image_id()
        # Entities start as available; no coordinator state is read here.
        self._last_published_available: bool = True
        if self._current_image_id:
            self._attr_image_last_updated = dt_util.utcnow()
        else:
            self._attr_image_last_updated = None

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
        return bool(self.coordinator.last_update_success)

    def _get_items(self) -> list[dict[str, Any]]:
        """Get the items list for this discovery type.

        Override in subclasses to return the appropriate list.
        """
        if self.coordinator.data is None:
            return []
        raw: object = self.coordinator.data.get(self._discovery_key, [])
        if not isinstance(raw, list):
            return []
        items: list[dict[str, Any]] = raw
        return items

    def _get_image_info(self) -> tuple[str | None, str | None]:
        """Get the item ID and image tag for the first item.

        Returns:
            Tuple of (item_id, tag) or (None, None) if no items.
        """
        items = self._get_items()
        if not items:
            return None, None

        item = items[0]
        item_id = str(item.get("Id", ""))
        if not item_id:
            return None, None

        item_type = str(item.get("Type", ""))
        series_id = item.get("SeriesId")
        image_tags: dict[str, str] = item.get("ImageTags", {})
        series_primary_tag = item.get("SeriesPrimaryImageTag")

        # For episodes, prefer series image
        if item_type == "Episode" and series_id:
            target_id = str(series_id)
            tag = str(series_primary_tag) if series_primary_tag else None
        else:
            target_id = item_id
            tag = image_tags.get("Primary")

        return target_id, tag

    def _update_image_id(self) -> None:
        """Update the current image identity from coordinator data.

        The identity is the (item ID, tag) pair, so a tag-only change on the
        first item refreshes the artwork (#368).
        """
        target_id, tag = self._get_image_info()
        self._current_image_id = target_id
        self._current_image_tag = tag

    async def async_image(self) -> bytes | None:
        """Return bytes of image by fetching from Emby server.

        This fetches the image directly from Emby using the client's
        credentials, avoiding the need for external URL access. Successful
        artwork is reused from the shared artwork cache, keyed by the
        configured user, item, thumbnail variant and tag (#374). Errors are
        never cached and return ``None``.
        """
        target_id, tag = self._get_image_info()
        if not target_id:
            return None

        # Build the Emby image URL (no credentials in the URL)
        image_url = self.coordinator.client.get_image_url(
            item_id=target_id,
            image_type="Primary",
            max_width=BROWSE_THUMBNAIL_MAX_WIDTH,
            max_height=BROWSE_THUMBNAIL_MAX_HEIGHT,
            tag=tag,
        )
        key = ArtworkKey(
            server_id=self.coordinator.server_id,
            user_id=self.coordinator.user_id or "",
            item_id=target_id,
            image_type="Primary",
            variant=f"maxWidth={BROWSE_THUMBNAIL_MAX_WIDTH}&maxHeight={BROWSE_THUMBNAIL_MAX_HEIGHT}",
            tag=tag,
        )

        async def _fetch() -> ArtworkOutcome:
            return await self._async_fetch_artwork(image_url)

        try:
            outcome = await get_artwork_cache(self._cache_hass).get_or_fetch(key, _fetch)
        except (aiohttp.ClientError, OSError, TimeoutError) as err:
            _LOGGER.debug("Error fetching image for %s: %s", self.entity_id, err)
            return None

        if outcome.body is None:
            _LOGGER.debug("Failed to fetch image for %s: HTTP %s", self.entity_id, outcome.status)
            return None
        self._attr_content_type = outcome.content_type
        return outcome.body

    async def _async_fetch_artwork(self, image_url: str) -> ArtworkOutcome:
        """Fetch one artwork variant from Emby, buffering only a bounded success body."""
        session = async_get_clientsession(self.hass)
        headers = {HEADER_AUTHORIZATION: self.coordinator.client.api_key}
        # #375: artwork keeps its own explicit limit, never the shared session's.
        timeout = aiohttp.ClientTimeout(total=IMAGE_FETCH_TIMEOUT)
        async with session.get(image_url, headers=headers, timeout=timeout) as response:
            content_type = response.headers.get("Content-Type", "image/jpeg")
            if response.status != HTTPStatus.OK:
                # Error body is never relayed; read at most a small prefix.
                await response.content.read(ERROR_BODY_READ_LIMIT)
                return ArtworkOutcome(status=response.status, content_type=content_type)
            body = await response.content.read(ARTWORK_CACHE_MAX_ENTRY_BYTES + 1)
            if len(body) > ARTWORK_CACHE_MAX_ENTRY_BYTES:
                return ArtworkOutcome(status=response.status, content_type=content_type)
            return ArtworkOutcome(status=response.status, content_type=content_type, body=body)

    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator.

        An (item ID, tag) identity change invalidates the cached artwork and
        publishes (#368). Availability (``last_update_success``) can flip on
        outage and recovery with an unchanged identity, so an availability
        transition also publishes. An unrelated update with the same identity
        and availability writes nothing.
        """
        old_identity = (self._current_image_id, self._current_image_tag)
        old_available = self._last_published_available
        self._update_image_id()
        available = self.available
        self._last_published_available = available

        identity_changed = (self._current_image_id, self._current_image_tag) != old_identity
        if identity_changed:
            self._cached_image = None
            self._attr_image_last_updated = dt_util.utcnow()
        elif available == old_available:
            return

        super()._handle_coordinator_update()


# =============================================================================
# Next Up Image
# =============================================================================


class EmbyNextUpImage(EmbyDiscoveryImageBase):
    """Image entity showing cover art for next up episode."""

    _attr_translation_key = "next_up_image"
    _discovery_key = "next_up"

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: EmbyDiscoveryCoordinator,
        server_name: str,
    ) -> None:
        """Initialize the next up image entity."""
        self._attr_unique_id = f"{coordinator.server_id}_{coordinator.user_id}_next_up_image"
        self._attr_name = f"{coordinator.user_name} Next Up"
        super().__init__(hass, coordinator, server_name)


# =============================================================================
# Continue Watching Image
# =============================================================================


class EmbyContinueWatchingImage(EmbyDiscoveryImageBase):
    """Image entity showing cover art for continue watching item."""

    _attr_translation_key = "continue_watching_image"
    _discovery_key = "continue_watching"

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: EmbyDiscoveryCoordinator,
        server_name: str,
    ) -> None:
        """Initialize the continue watching image entity."""
        self._attr_unique_id = (
            f"{coordinator.server_id}_{coordinator.user_id}_continue_watching_image"
        )
        self._attr_name = f"{coordinator.user_name} Continue Watching"
        super().__init__(hass, coordinator, server_name)


# =============================================================================
# Recently Added Image
# =============================================================================


class EmbyRecentlyAddedImage(EmbyDiscoveryImageBase):
    """Image entity showing cover art for recently added item."""

    _attr_translation_key = "recently_added_image"
    _discovery_key = "recently_added"

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: EmbyDiscoveryCoordinator,
        server_name: str,
    ) -> None:
        """Initialize the recently added image entity."""
        self._attr_unique_id = f"{coordinator.server_id}_{coordinator.user_id}_recently_added_image"
        self._attr_name = f"{coordinator.user_name} Recently Added"
        super().__init__(hass, coordinator, server_name)


# =============================================================================
# Suggestions Image
# =============================================================================


class EmbySuggestionsImage(EmbyDiscoveryImageBase):
    """Image entity showing cover art for suggested item."""

    _attr_translation_key = "suggestions_image"
    _discovery_key = "suggestions"

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: EmbyDiscoveryCoordinator,
        server_name: str,
    ) -> None:
        """Initialize the suggestions image entity."""
        self._attr_unique_id = f"{coordinator.server_id}_{coordinator.user_id}_suggestions_image"
        self._attr_name = f"{coordinator.user_name} Suggestions"
        super().__init__(hass, coordinator, server_name)


__all__ = [
    "EmbyContinueWatchingImage",
    "EmbyDiscoveryImageBase",
    "EmbyNextUpImage",
    "EmbyRecentlyAddedImage",
    "EmbySuggestionsImage",
]
