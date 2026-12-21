"""Emby Media Source implementation.

This module provides media source functionality that allows Emby content
to be played on any Home Assistant media player, not just Emby clients.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING, Final

from homeassistant.components.media_player import MediaClass
from homeassistant.components.media_player.browse_media import (
    BrowseMedia,
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.components.media_player.errors import BrowseError
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.util.hass_dict import HassKey

from .browse import (
    BROWSE_PAGE_SIZE as BROWSE_PAGE_SIZE,
)
from .browse import (
    FLAT_LIBRARY_FOLDERS,
    VIRTUAL_FOLDERS,
    async_browse_error,
    async_browse_labels,
    async_browse_title,
    async_flat_library_page,
    async_flat_library_title,
    async_page_links,
    async_require_browse_profile,
    async_virtual_folder_page,
    async_virtual_folder_titles,
    can_expand_emby_type,
    can_play_emby_type,
    emby_types_for_search,
    has_next_page,
    is_browse_decade,
    letter_filter,
    parse_browse_offset,
    require_current_browse_profile,
    validate_browse_items,
)
from .const import (
    CONF_DIRECT_PLAY,
    CONF_MAX_AUDIO_BITRATE,
    CONF_MAX_VIDEO_BITRATE,
    CONF_VIDEO_CONTAINER,
    DEFAULT_DIRECT_PLAY,
    DEFAULT_VIDEO_CONTAINER,
    DOMAIN,
    DeviceProfile,
    EmbyBrowseItem,
    EmbyItemsResponse,
    MediaSourceInfo,
    generate_play_session_id,
    get_configured_user_id,
    get_ha_device_id,
)
from .exceptions import EmbyError
from .mp4_duration import MAX_RUNTIME_TICKS, MP4_DURATION_PARAM
from .playback_tracks import (
    TRACKS_ROUTE,
    NoTrackChoices,
    TrackBrowser,
    async_track_labels,
    is_video_library,
    resolve_browser_hls,
)
from .profiles import get_device_profile
from .stream_proxy import VIDEO_CONTAINER_MIME, is_valid_media_source_id

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .coordinator import EmbyDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

# Issue #353: media-source search (HA 2026.8+, core PR 175485) is opt-in by
# feature detection. Older Home Assistant (for example the pinned 2026.2.3)
# has no MediaSource.async_search_media, so search is never advertised there and
# the media source still imports and browses. The minimum HA version is unchanged.
SEARCH_CONTRACT_AVAILABLE: bool = hasattr(MediaSource, "async_search_media")

# Issue #522: the integration's own reference to the source that HA created. HA
# 2026.10 removed the shared hass.data["media_source"] map, and its replacement is
# private, so unload and playback completion read this key on every HA version.
DATA_EMBY_MEDIA_SOURCE: Final[HassKey[EmbyMediaSource]] = HassKey(f"{DOMAIN}_media_source")


# Explicit keys for the generic item routes (including legacy aliases).
_ITEM_ROUTE_LABELS: Final[dict[str, str]] = {
    "album": "album",
    "artist": "artist",
    "audio": "audio",
    "collectionfolder": "folder",
    "episode": "episode",
    "folder": "folder",
    "movie": "movie",
    "musicalbum": "album",
    "musicartist": "artist",
    "musicvideo": "music_video",
    "person": "person",
    "season": "season",
    "series": "series",
    "track": "track",
    "trailer": "trailer",
    "tvchannel": "channel",
    "video": "video",
}


def _mime_for_container(container: str, item_label: str) -> str:
    """Return the MIME type of a video container (issue #345).

    An unrecognised container falls back to video/mp4 and logs a warning that
    names the item and the container value. No URL or credential is logged.

    Args:
        container: The container name (for example mp4, mkv, webm or avi).
        item_label: The media identifier, used only in the fallback warning.

    Returns:
        The MIME type for a known container, otherwise the video/mp4 fallback.
    """
    mime = VIDEO_CONTAINER_MIME.get(container)
    if mime is None:
        _LOGGER.warning(
            "Unrecognised container %r for %s; returning fallback MIME video/mp4",
            container,
            item_label,
        )
        return "video/mp4"
    return mime


# Issue #347: bound the transcode session registry. A session is only tracked
# until it expires (monotonic clock) or the per-entry cap evicts the oldest.
# Expired sessions are not stopped on cleanup; the server reaps them itself.
SESSION_TTL_SECONDS: float = 3600.0
MAX_TRACKED_SESSIONS_PER_ENTRY: int = 50
# Issue #602: one budget for the entire entry, including queued stops.
TRANSCODE_CLEANUP_CONCURRENCY: int = 4
TRANSCODE_CLEANUP_TIMEOUT: float = 5.0


@dataclass(frozen=True)
class _SessionRecord:
    """A tracked transcode session owned by one config entry."""

    device_id: str
    registered_at: float


# Issue #338: browse list views request one bounded page at a time. The page
# size is a named constant; a next-page node is emitted only while more items
# exist, so the library is never fetched whole just to count it.
_PAGE_SUFFIX_RE = re.compile(r"^(?P<base>.+)/page/(?P<start>\d+)$")
_CONTAINER_ROUTES = frozenset({"playlist", "collection", "boxset"})
_PAGED_FOLDERS = frozenset(
    {
        "library",
        "season",
        "folder",
        "album",
        *_CONTAINER_ROUTES,
        "moviecollection",
        "musicplaylists",
        *FLAT_LIBRARY_FOLDERS,
    }
)
_PAGED_FILTERS = frozenset(
    {
        "movieazletter",
        "movieyearitems",
        "moviedecadeitems",
        "moviegenreitems",
        "moviestudioitems",
        "tvazletter",
        "tvyearitems",
        "tvdecadeitems",
        "tvgenreitems",
        "tvstudioitems",
        "musicartistletter",
        "musicalbumletter",
        "musicgenreitems",
    }
)


def split_page_marker(item_id: str | None) -> tuple[str | None, int]:
    """Split a trailing ``/page/<StartIndex>`` marker off an item id (issue #338).

    Args:
        item_id: The item id from the identifier, possibly carrying a page marker.

    Returns:
        Tuple of (base item id, StartIndex). StartIndex is 0 when no marker exists.
    """
    if item_id is None:
        return None, 0
    match = _PAGE_SUFFIX_RE.match(item_id)
    if match is None:
        if "/page/" in item_id:
            _LOGGER.debug(
                "Unmatched page marker in item id %r; browsing from StartIndex 0", item_id
            )
        return item_id, 0
    return match.group("base"), parse_browse_offset(match.group("start"))


def has_more_pages(result: EmbyItemsResponse, start_index: int) -> bool:
    """Return True when another page follows this one (issues #338, #432).

    A short page (fewer than BROWSE_PAGE_SIZE items) always ends paging. For a
    full page, a usable positive TotalRecordCount decides: paging continues only
    while start_index + len(items) is below it. When the count is missing, None,
    non-numeric, a bool, or 0, it is unusable and a full page is treated as
    maybe-more, so the library is never fetched whole just to count it.

    Args:
        result: The items response for the page just fetched.
        start_index: The StartIndex the page was requested with.

    Returns:
        True when a next-page node should be emitted.
    """
    return has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index)


def _page_id(base_id: str, start_index: int) -> str:
    """Distinguish navigation links from bookmarks and playable IDs."""
    return f"{base_id}/page/{start_index}"


def _mark_searchable(node: BrowseMediaSource) -> BrowseMediaSource:
    """Flag a browse node as searchable when this HA supports search (issue #353).

    The attribute is only set when the contract is present, so an older Home
    Assistant never receives the flag. Returns the node for chaining.

    Args:
        node: The browse node to flag (typically a server directory).

    Returns:
        The same node, flagged when search is available.
    """
    if SEARCH_CONTRACT_AVAILABLE:
        node.can_search = True
    return node


def _nav_node(
    coordinator: EmbyDataUpdateCoordinator,
    content_type: str,
    item_id: str | None,
    title: str,
    media_content_type: str,
) -> BrowseMediaSource:
    """Build one previous/next navigation node."""
    return BrowseMediaSource(
        domain=DOMAIN,
        identifier=build_identifier(coordinator.server_id, content_type, item_id),
        media_class=MediaClass.DIRECTORY,
        media_content_type=media_content_type,
        title=title,
        can_play=False,
        can_expand=True,
    )


async def async_get_media_source(hass: HomeAssistant) -> EmbyMediaSource:
    """Set up Emby media source.

    Args:
        hass: Home Assistant instance.

    Returns:
        Emby media source instance.
    """
    source = EmbyMediaSource(hass)
    hass.data[DATA_EMBY_MEDIA_SOURCE] = source
    return source


def parse_identifier(
    identifier: str,
) -> tuple[str, str | None, str | None]:
    """Parse media source identifier.

    Format: server_id/content_type/item_id
    Examples:
        "server-123" -> ("server-123", None, None)
        "server-123/library/lib-456" -> ("server-123", "library", "lib-456")
        "server-123/movie/item-789" -> ("server-123", "movie", "item-789")

    Args:
        identifier: The identifier string to parse.

    Returns:
        Tuple of (server_id, content_type, item_id).
    """
    parts = identifier.split("/", 2)
    server_id = parts[0]
    content_type = parts[1] if len(parts) > 1 else None
    item_id = parts[2] if len(parts) > 2 else None
    return server_id, content_type, item_id


def build_identifier(
    server_id: str,
    content_type: str | None = None,
    item_id: str | None = None,
) -> str:
    """Build media source identifier.

    Args:
        server_id: The Emby server ID.
        content_type: Optional content type.
        item_id: Optional item ID.

    Returns:
        Formatted identifier string.
    """
    if content_type is None:
        return server_id
    if item_id is None:
        return f"{server_id}/{content_type}"
    return f"{server_id}/{content_type}/{item_id}"


class EmbyMediaSource(MediaSource):
    """Emby media source for Home Assistant.

    Allows browsing and playing Emby content on any HA media player.
    """

    name: str = "Emby"

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize Emby media source.

        Args:
            hass: Home Assistant instance.
        """
        super().__init__(DOMAIN)
        self.hass = hass
        # Issue #347: tracked transcode sessions, keyed by owning config entry
        # id -> (play_session_id -> record). Insertion order gives eviction order.
        self._active_sessions: dict[str, OrderedDict[str, _SessionRecord]] = {}

    def _entry_sessions(self, entry_id: str, now: float) -> OrderedDict[str, _SessionRecord]:
        """Return the entry's session map, pruning expired records first.

        Args:
            entry_id: The owning config entry id.
            now: The monotonic reading for this operation.

        Returns:
            The entry's live session map (may be empty).
        """
        sessions = self._active_sessions.get(entry_id)
        if sessions is None:
            return OrderedDict()
        for play_session_id, record in list(sessions.items()):
            if now - record.registered_at >= SESSION_TTL_SECONDS:
                del sessions[play_session_id]
                _LOGGER.debug("Expired transcoding session %s", play_session_id)
        if not sessions:
            del self._active_sessions[entry_id]
            return OrderedDict()
        return sessions

    def register_session(self, entry_id: str, play_session_id: str, device_id: str) -> None:
        """Register an active transcoding session for one config entry.

        Args:
            entry_id: The owning config entry id.
            play_session_id: The play session ID from Emby.
            device_id: The device ID associated with the session.
        """
        now = monotonic()
        sessions = self._entry_sessions(entry_id, now)
        sessions[play_session_id] = _SessionRecord(
            device_id=device_id,
            registered_at=now,
        )
        sessions.move_to_end(play_session_id)
        while len(sessions) > MAX_TRACKED_SESSIONS_PER_ENTRY:
            evicted, _ = sessions.popitem(last=False)
            _LOGGER.debug("Evicted transcoding session %s over cap", evicted)
        self._active_sessions[entry_id] = sessions
        _LOGGER.debug(
            "Registered transcoding session %s for device %s",
            play_session_id,
            device_id,
        )

    def release_session(self, entry_id: str, play_session_id: str) -> None:
        """Retire one tracked session because its playback completed (issue #422).

        Only the named record is removed. No stop request is sent: Emby reports
        the playback as stopped, so the transcode is already finished. An
        unknown id leaves the registry unchanged.

        Args:
            entry_id: The owning config entry id.
            play_session_id: The play session ID of the completed playback.
        """
        sessions = self._active_sessions.get(entry_id)
        if sessions is None or sessions.pop(play_session_id, None) is None:
            return
        _LOGGER.debug("Released transcoding session %s on playback completion", play_session_id)
        if not sessions:
            del self._active_sessions[entry_id]

    def get_active_sessions(self, entry_id: str) -> dict[str, str]:
        """Get a copy of one entry's live transcoding sessions.

        Args:
            entry_id: The owning config entry id.

        Returns:
            Dictionary mapping play_session_id to device_id.
        """
        return {
            play_session_id: record.device_id
            for play_session_id, record in self._entry_sessions(entry_id, monotonic()).items()
        }

    async def async_cleanup_entry_sessions(
        self,
        entry_id: str,
        coordinator: EmbyDataUpdateCoordinator,
    ) -> None:
        """Best-effort stop and release live sessions owned by one config entry.

        Called on that entry's unload. Only this entry's records are touched,
        and stops go through its own client. Unfinished stops are cancelled at
        the shared deadline. Records are released even if unload is cancelled.

        Args:
            entry_id: The config entry being unloaded.
            coordinator: The unloading entry's coordinator (its client).
        """
        sessions = self._entry_sessions(entry_id, monotonic())
        if not sessions:
            self._active_sessions.pop(entry_id, None)
            return

        _LOGGER.debug(
            "Cleaning up %d transcoding sessions for entry %s",
            len(sessions),
            entry_id,
        )

        # Snapshot the records; playback completion can mutate the registry
        # while stops are in flight. Workers consume the same iterator.
        pending = iter(tuple(sessions.items()))

        async def stop_sessions() -> None:
            for play_session_id, record in pending:
                try:
                    await coordinator.client.async_stop_transcoding(
                        device_id=record.device_id,
                        play_session_id=play_session_id,
                    )
                    _LOGGER.debug(
                        "Stopped transcoding session %s for device %s",
                        play_session_id,
                        record.device_id,
                    )
                except Exception:
                    _LOGGER.warning(
                        "Failed to stop transcoding session %s",
                        play_session_id,
                        exc_info=True,
                    )

        try:
            async with asyncio.timeout(TRANSCODE_CLEANUP_TIMEOUT), asyncio.TaskGroup() as workers:
                for _ in range(min(len(sessions), TRANSCODE_CLEANUP_CONCURRENCY)):
                    workers.create_task(stop_sessions())
        except TimeoutError:
            _LOGGER.warning("Reached transcode cleanup deadline for entry %s", entry_id)
        finally:
            self._active_sessions.pop(entry_id, None)

    def _get_coordinators(self) -> dict[str, EmbyDataUpdateCoordinator]:
        """Get all configured Emby coordinators.

        Returns:
            Dictionary mapping server IDs to coordinators.
        """
        coordinators: dict[str, EmbyDataUpdateCoordinator] = {}

        # Get coordinators from config entries' runtime_data
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if hasattr(entry, "runtime_data") and entry.runtime_data is not None:
                coordinator = entry.runtime_data.session_coordinator
                if hasattr(coordinator, "server_id"):
                    coordinators[coordinator.server_id] = coordinator

        return coordinators

    def _get_coordinator(self, server_id: str) -> EmbyDataUpdateCoordinator | None:
        """Get coordinator for a specific server.

        Args:
            server_id: The server ID to look up.

        Returns:
            The coordinator or None if not found.
        """
        return self._get_coordinators().get(server_id)

    async def _async_get_user_id(self, coordinator: EmbyDataUpdateCoordinator) -> str | None:
        """Return the Emby user this config entry is scoped to (issue #340).

        Identity comes only from the entry's configured user, never from the
        order of active sessions. Search and resolution retain their existing
        behavior for unscoped entries; browse uses async_require_browse_profile.

        Args:
            coordinator: The server's coordinator; its config entry holds the
                configured user.

        Returns:
            The configured user ID, or None for an unscoped entry.

        Raises:
            Unresolvable: If the configured user no longer exists on the server.
        """
        configured = get_configured_user_id(coordinator.config_entry)
        if configured is None:
            return None

        try:
            users = await coordinator.client.async_get_users()
        except EmbyError as err:
            raise Unresolvable(
                f"Could not verify configured Emby user {configured}: {err}"
            ) from err

        if not any(str(user.get("Id", "")) == configured for user in users):
            raise Unresolvable(
                f"Configured Emby user {configured} no longer exists. "
                "Remove and re-add the Emby integration entry, choosing an existing user during setup."
            )
        return configured

    async def async_search_media(
        self,
        item: MediaSourceItem,
        query: SearchMediaQuery,
    ) -> SearchMedia:
        """Search one server's library as the entry's configured user (issue #353).

        Scoping is the same as browse (issue #340): the entry's configured user,
        never the order of active sessions, so no client needs to be active. Each
        hit is built with the shared mapping (issue #354) and carries this
        server's id, so it opens or resolves on the selected server only.

        A blank term, an unscoped entry, or the aggregate root has no results and
        returns an empty SearchMedia (not an error). An unknown server or a
        failed upstream search is Unresolvable.

        Args:
            item: The media source item; its identifier names the server.
            query: The search query (term and optional media type filter).

        Returns:
            SearchMedia with the matching items for the selected server.

        Raises:
            Unresolvable: If the server is unknown, the configured user cannot be
                verified, or the Emby search fails.
        """
        if item.identifier is None:
            return SearchMedia(result=[])

        server_id, _, _ = parse_identifier(item.identifier)
        coordinator = self._get_coordinator(server_id)
        if coordinator is None:
            raise Unresolvable(f"Server {server_id} not found")

        term = query.search_query.strip()
        if not term:
            return SearchMedia(result=[])

        # Issue #450: the caller's media type and class filters narrow the search.
        allowed_types = emby_types_for_search(query)
        if allowed_types is not None and not allowed_types:
            # Contradictory filters (for example music with a movie class) match nothing.
            return SearchMedia(result=[])

        user_id = await self._async_get_user_id(coordinator)
        if user_id is None:
            return SearchMedia(result=[])

        include_item_types = ",".join(sorted(allowed_types)) if allowed_types is not None else None
        try:
            items = await coordinator.client.async_search_items(
                user_id=user_id,
                search_term=term,
                include_item_types=include_item_types,
            )
        except (EmbyError, ValueError) as err:
            raise Unresolvable(f"Emby search failed on {server_id}: {err}") from err

        # Issue #450: never return a type the caller excluded, even if Emby did.
        if allowed_types is not None:
            items = [found for found in items if found["Type"] in allowed_types]

        results: list[BrowseMedia] = [
            self._item_to_browse_media_source(coordinator, found) for found in items
        ]
        return SearchMedia(result=results)

    async def async_browse_media(
        self,
        item: MediaSourceItem,
    ) -> BrowseMediaSource:
        """Browse Emby media.

        Args:
            item: The media source item to browse.

        Returns:
            Browse result with children.

        Raises:
            BrowseError: If the server, profile, folder, or its items cannot be browsed.
        """
        if item.identifier is None:
            return await self._async_browse_root()

        server_id, content_type, route = parse_identifier(item.identifier)
        if content_type == TRACKS_ROUTE:
            coordinator = self._get_coordinator(server_id)
            if coordinator is None:
                raise await async_browse_error(self.hass, "browse_server_unavailable")
            user_id = await async_require_browse_profile(coordinator, self.hass)
            labels = await async_track_labels(self.hass)
            try:
                return await TrackBrowser(self.hass, coordinator, user_id, labels).browse(route)
            except NoTrackChoices as err:
                raise BrowseError(labels["unavailable"]) from err
            except EmbyError as err:
                raise BrowseError(labels["stale"]) from err
        # Select the specialized container route before validating page markers.
        # Keep other route types and the IDs themselves unchanged.
        if content_type is not None and (canonical := content_type.lower()) in _CONTAINER_ROUTES:
            content_type = canonical
        try:
            if content_type in FLAT_LIBRARY_FOLDERS and (
                route is None or re.fullmatch(r"[^/]+(?:/page/[0-9]+)?", route) is None
            ):
                raise ValueError("Invalid flat library route")
            if content_type in VIRTUAL_FOLDERS and route is not None:
                if not route.startswith("page/"):
                    raise ValueError("Invalid virtual folder route")
                item_id, start_index = None, parse_browse_offset(route.removeprefix("page/"))
            else:
                item_id, start_index = split_page_marker(route)
        except ValueError as err:
            raise await async_browse_error(self.hass, "browse_unknown_folder") from err
        is_page = route != item_id
        if route is not None and "/page/" in route:
            # Preserve the legacy page-one fallback for an invalid trailing marker.
            if not is_page:
                base, _, suffix = route.rpartition("/page/")
                if suffix and "/" not in suffix and "/page/" not in base:
                    item_id = base
            parts = item_id.split("/") if item_id else []
            if not (
                (len(parts) == 1 and content_type in _PAGED_FOLDERS)
                or (len(parts) == 2 and content_type in _PAGED_FILTERS)
            ):
                raise await async_browse_error(self.hass, "browse_unknown_folder")

        coordinator = self._get_coordinator(server_id)
        if coordinator is None:
            raise await async_browse_error(self.hass, "browse_server_unavailable")

        user_id = await async_require_browse_profile(coordinator, self.hass)
        try:
            page = await self._async_browse_node(
                coordinator, user_id, content_type, item_id, start_index
            )
            if is_page:
                page.identifier = item.identifier
                page.media_content_id = item.media_source_id
            return page
        except EmbyError as err:
            raise await async_browse_error(self.hass, "browse_request_failed") from err

    async def _async_page_nodes(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        content_type: str,
        base_id: str,
        start_index: int,
        has_more: bool,
        media_content_type: str = "video/",
    ) -> list[BrowseMediaSource]:
        """Build native navigation tiles with localized titles."""
        return [
            _nav_node(
                coordinator, content_type, _page_id(base_id, offset), title, media_content_type
            )
            for offset, title in await async_page_links(self.hass, start_index, has_more)
        ]

    async def _async_browse_node(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        content_type: str | None,
        item_id: str | None,
        start_index: int,
    ) -> BrowseMediaSource:
        """Dispatch a browse request with its verified profile."""
        if content_type is None:
            # Browse server libraries
            return await self._async_browse_server(coordinator, user_id)

        if content_type in VIRTUAL_FOLDERS:
            return await self._async_browse_virtual_folder(
                coordinator, user_id, content_type, start_index
            )

        parts = item_id.split("/") if item_id is not None else []
        if any(not part.strip() for part in parts):
            raise await async_browse_error(self.hass, "browse_unknown_folder")
        single_id = item_id if len(parts) == 1 else None

        if content_type in FLAT_LIBRARY_FOLDERS and single_id:
            return await self._async_browse_flat_library(
                coordinator, user_id, content_type, single_id, start_index
            )

        if content_type == "library" and single_id:
            # Browse library contents
            return await self._async_browse_library(
                coordinator, user_id, single_id, start_index=start_index
            )

        if content_type == "livetv" and not parts:
            # Browse Live TV channels
            return await self._async_browse_livetv(coordinator, user_id)

        # Movie library category routing
        if content_type == "movielibrary" and single_id:
            return await self._async_browse_movie_library(coordinator, single_id)
        if content_type == "movieaz" and single_id:
            return await self._async_browse_movie_az(coordinator, single_id)
        if content_type == "movieazletter" and len(parts) == 2:
            return await self._async_browse_movies_by_letter(
                coordinator, user_id, parts[0], parts[1], start_index=start_index
            )
        if content_type == "movieyear" and single_id:
            return await self._async_browse_movie_years(coordinator, user_id, single_id)
        if (
            content_type == "movieyearitems"
            and len(parts) == 2
            and re.fullmatch(r"[0-9]{4}", parts[1])
        ):
            return await self._async_browse_movies_by_year(
                coordinator, user_id, parts[0], parts[1], start_index=start_index
            )
        if content_type == "moviedecade" and single_id:
            return await self._async_browse_movie_decades(coordinator, single_id)
        if (
            content_type == "moviedecadeitems"
            and len(parts) == 2
            and is_browse_decade(parts[1], suffix="s")
        ):
            return await self._async_browse_movies_by_decade(
                coordinator, user_id, parts[0], parts[1], start_index=start_index
            )
        if content_type == "moviegenre" and single_id:
            return await self._async_browse_movie_genres(coordinator, user_id, single_id)
        if content_type == "moviegenreitems" and len(parts) == 2:
            return await self._async_browse_movies_by_genre(
                coordinator, user_id, parts[0], parts[1], start_index=start_index
            )
        if content_type == "moviecollection" and single_id:
            return await self._async_browse_movie_collections(
                coordinator, user_id, single_id, start_index=start_index
            )
        if content_type == "moviestudio" and single_id:
            return await self._async_browse_movie_studios(coordinator, user_id, single_id)
        if content_type == "moviestudioitems" and len(parts) == 2:
            return await self._async_browse_movies_by_studio(
                coordinator, user_id, parts[0], parts[1], start_index=start_index
            )

        # TV library category routing
        if content_type == "tvlibrary" and single_id:
            return await self._async_browse_tv_library(coordinator, single_id)
        if content_type == "tvaz" and single_id:
            return await self._async_browse_tv_az(coordinator, single_id)
        if content_type == "tvazletter" and len(parts) == 2:
            return await self._async_browse_tv_by_letter(
                coordinator, user_id, parts[0], parts[1], start_index=start_index
            )
        if content_type == "tvyear" and single_id:
            return await self._async_browse_tv_years(coordinator, user_id, single_id)
        if (
            content_type == "tvyearitems"
            and len(parts) == 2
            and re.fullmatch(r"[0-9]{4}", parts[1])
        ):
            return await self._async_browse_tv_by_year(
                coordinator, user_id, parts[0], parts[1], start_index=start_index
            )
        if content_type == "tvdecade" and single_id:
            return await self._async_browse_tv_decades(coordinator, single_id)
        if (
            content_type == "tvdecadeitems"
            and len(parts) == 2
            and is_browse_decade(parts[1], suffix="s")
        ):
            return await self._async_browse_tv_by_decade(
                coordinator, user_id, parts[0], parts[1], start_index=start_index
            )
        if content_type == "tvgenre" and single_id:
            return await self._async_browse_tv_genres(coordinator, user_id, single_id)
        if content_type == "tvgenreitems" and len(parts) == 2:
            return await self._async_browse_tv_by_genre(
                coordinator, user_id, parts[0], parts[1], start_index=start_index
            )
        if content_type == "tvstudio" and single_id:
            return await self._async_browse_tv_studios(coordinator, user_id, single_id)
        if content_type == "tvstudioitems" and len(parts) == 2:
            return await self._async_browse_tv_by_studio(
                coordinator, user_id, parts[0], parts[1], start_index=start_index
            )

        # Music library category routing
        if content_type == "musiclibrary" and single_id:
            return await self._async_browse_music_library(coordinator, single_id)
        if content_type == "musicartists" and single_id:
            return await self._async_browse_music_artists(coordinator, single_id)
        if content_type == "musicartistletter" and len(parts) == 2:
            return await self._async_browse_artists_by_letter(
                coordinator, user_id, parts[0], parts[1], start_index=start_index
            )
        if content_type == "musicalbums" and single_id:
            return await self._async_browse_music_albums(coordinator, single_id)
        if content_type == "musicalbumletter" and len(parts) == 2:
            return await self._async_browse_albums_by_letter(
                coordinator, user_id, parts[0], parts[1], start_index=start_index
            )
        if content_type == "musicgenres" and single_id:
            return await self._async_browse_music_genres(coordinator, user_id, single_id)
        if content_type == "musicgenreitems" and len(parts) == 2:
            return await self._async_browse_genre_items(
                coordinator, user_id, parts[0], parts[1], start_index=start_index
            )
        if content_type == "musicplaylists" and single_id:
            return await self._async_browse_music_playlists(
                coordinator, user_id, single_id, start_index=start_index
            )

        # Issue #354: a playlist or collection opens into its own children.
        if content_type in _CONTAINER_ROUTES and single_id:
            return await self._async_browse_container(
                coordinator, user_id, content_type, single_id, start_index=start_index
            )

        # Preserve emitted expandable types and older one-ID item URLs.
        if single_id and (
            can_expand_emby_type(content_type)
            or can_play_emby_type(content_type)
            or content_type in {"artist", "person", "track"}
        ):
            return await self._async_browse_item(
                coordinator, user_id, content_type, single_id, start_index=start_index
            )
        raise await async_browse_error(self.hass, "browse_unknown_folder")

    async def _async_browse_root(self) -> BrowseMediaSource:
        """Browse root - show all configured servers.

        Returns:
            Browse result with server list.
        """
        children: list[BrowseMediaSource] = []
        coordinators = self._get_coordinators()

        for server_id, coordinator in coordinators.items():
            children.append(
                _mark_searchable(
                    BrowseMediaSource(
                        domain=DOMAIN,
                        identifier=server_id,
                        media_class=MediaClass.DIRECTORY,
                        media_content_type="video/",
                        title=coordinator.server_name,
                        can_play=False,
                        can_expand=True,
                        thumbnail=None,
                    )
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=None,
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title="Emby",
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_server(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
    ) -> BrowseMediaSource:
        """Browse a server's libraries.

        Args:
            coordinator: The server's coordinator.

        Returns:
            Browse result with library list.
        """
        children: list[BrowseMediaSource] = []

        views = await coordinator.client.async_get_user_views(user_id)

        for view in views:
            view_id = view["Id"]
            view_name = view["Name"]
            collection_type = view.get("CollectionType", "")

            # Determine media class based on collection type
            media_class = self._get_media_class_for_collection(collection_type)

            thumbnail = None
            if view.get("ImageTags", {}).get("Primary"):
                thumbnail = coordinator.get_image_url(view_id)

            # Use special identifier for each library type
            # Use MIME type prefixes for compatibility with audio-only devices
            if collection_type == "livetv":
                identifier = build_identifier(coordinator.server_id, "livetv")
                media_content_type = "video/"
            elif collection_type == "movies":
                identifier = build_identifier(coordinator.server_id, "movielibrary", view_id)
                media_content_type = "video/"
            elif collection_type == "tvshows":
                identifier = build_identifier(coordinator.server_id, "tvlibrary", view_id)
                media_content_type = "video/"
            elif collection_type == "music":
                identifier = build_identifier(coordinator.server_id, "musiclibrary", view_id)
                media_content_type = "audio/"
            else:
                identifier = build_identifier(coordinator.server_id, "library", view_id)
                media_content_type = "video/"

            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=identifier,
                    media_class=media_class,
                    media_content_type=media_content_type,
                    title=view_name,
                    can_play=False,
                    can_expand=True,
                    thumbnail=thumbnail,
                )
            )

        children.extend(
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=build_identifier(coordinator.server_id, kind),
                media_class=MediaClass.DIRECTORY,
                media_content_type="video/",
                title=title,
                can_play=False,
                can_expand=True,
            )
            for kind, title in (await async_virtual_folder_titles(self.hass)).items()
        )
        if any(is_video_library(view) for view in views):
            # Do not change ordinary library routes or query per video.
            labels = await async_track_labels(self.hass)
            children.append(_nav_node(coordinator, TRACKS_ROUTE, None, labels["folder"], "video/"))
        return _mark_searchable(
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=coordinator.server_id,
                media_class=MediaClass.DIRECTORY,
                media_content_type="video/",
                title=coordinator.server_name,
                can_play=False,
                can_expand=True,
                children=children,
            )
        )

    async def _async_browse_virtual_folder(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        kind: str,
        start_index: int,
    ) -> BrowseMediaSource:
        """Return regular item IDs and signed thumbnails inside the virtual route."""
        result = await async_virtual_folder_page(coordinator, user_id, kind, start_index)
        children = [
            self._item_to_browse_media_source(coordinator, item) for item in result["Items"]
        ]
        children.extend(
            _nav_node(coordinator, kind, f"page/{offset}", title, "video/")
            for offset, title in await async_page_links(
                self.hass, start_index, has_more_pages(result, start_index)
            )
        )
        title = (await async_virtual_folder_titles(self.hass))[kind]
        require_current_browse_profile(coordinator, user_id)
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, kind),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=title,
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_flat_library(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        kind: str,
        library_id: str,
        start_index: int,
    ) -> BrowseMediaSource:
        """Render ordinary item tiles and retain the library in page links."""
        result = await async_flat_library_page(coordinator, user_id, kind, library_id, start_index)
        children = [
            self._item_to_browse_media_source(coordinator, item) for item in result["Items"]
        ]
        children.extend(
            await self._async_page_nodes(
                coordinator, kind, library_id, start_index, has_more_pages(result, start_index)
            )
        )
        title = await async_flat_library_title(self.hass, kind)
        require_current_browse_profile(coordinator, user_id)
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, kind, library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=title,
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_library(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse a library's contents.

        Args:
            coordinator: The server's coordinator.
            library_id: The library ID to browse.

        Returns:
            Browse result with library contents.
        """
        children: list[BrowseMediaSource] = []

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        page_more = has_more_pages(result, start_index)

        for item in result.get("Items", []):
            item_browse = self._item_to_browse_media_source(coordinator, item)
            children.append(item_browse)

        children.extend(
            await self._async_page_nodes(
                coordinator, "library", library_id, start_index, page_more, "video/"
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "library", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=await async_browse_title(self.hass, "library"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_livetv(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
    ) -> BrowseMediaSource:
        """Browse Live TV channels.

        Args:
            coordinator: The server's coordinator.

        Returns:
            Browse result with Live TV channels.
        """
        children: list[BrowseMediaSource] = []

        channels = await coordinator.client.async_get_live_tv_channels(user_id)

        for channel in channels:
            item_browse = self._item_to_browse_media_source(coordinator, channel)
            children.append(item_browse)

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "livetv"),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=await async_browse_title(self.hass, "live_tv"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    # ==================== Movie Library Browsing ====================

    async def _async_browse_movie_library(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse movie library categories."""
        labels = await async_browse_labels(self.hass)
        categories = [
            ("A-Z", "movieaz", MediaClass.DIRECTORY),
            (labels["year"], "movieyear", MediaClass.DIRECTORY),
            (labels["decade"], "moviedecade", MediaClass.DIRECTORY),
            (labels["genre"], "moviegenre", MediaClass.DIRECTORY),
            (labels["studio"], "moviestudio", MediaClass.DIRECTORY),
            (labels["collections"], "moviecollection", MediaClass.DIRECTORY),
            (
                await async_flat_library_title(self.hass, "allmovies"),
                "allmovies",
                MediaClass.DIRECTORY,
            ),
        ]

        children: list[BrowseMediaSource] = []
        for title, content_type, media_class in categories:
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(coordinator.server_id, content_type, library_id),
                    media_class=media_class,
                    media_content_type="video/",
                    title=title,
                    can_play=False,
                    can_expand=True,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "movielibrary", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=labels["movies"],
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movie_az(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse movies A-Z menu."""
        letters = [*"ABCDEFGHIJKLMNOPQRSTUVWXYZ", "#"]
        children: list[BrowseMediaSource] = []

        for letter in letters:
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(
                        coordinator.server_id, "movieazletter", f"{library_id}/{letter}"
                    ),
                    media_class=MediaClass.DIRECTORY,
                    media_content_type="video/",
                    title=letter,
                    can_play=False,
                    can_expand=True,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "movieaz", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title="A-Z",
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movies_by_letter(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        letter: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse movies starting with a letter."""
        children: list[BrowseMediaSource] = []

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Movie",
            recursive=True,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
            **letter_filter(letter),
        )
        page_more = has_more_pages(result, start_index)
        for item in result.get("Items", []):
            children.append(self._item_to_browse_media_source(coordinator, item))

        children.extend(
            await self._async_page_nodes(
                coordinator,
                "movieazletter",
                f"{library_id}/{letter}",
                start_index,
                page_more,
                "video/",
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(
                coordinator.server_id, "movieazletter", f"{library_id}/{letter}"
            ),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=letter,
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movie_years(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse available years for movies."""
        children: list[BrowseMediaSource] = []

        years = await coordinator.client.async_get_years(
            user_id, parent_id=library_id, include_item_types="Movie"
        )

        labels = await async_browse_labels(self.hass)
        for year_item in years:
            year_name = year_item.get("Name", labels["unknown"])
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(
                        coordinator.server_id,
                        "movieyearitems",
                        f"{library_id}/{year_name}",
                    ),
                    media_class=MediaClass.DIRECTORY,
                    media_content_type="video/",
                    title=year_name,
                    can_play=False,
                    can_expand=True,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "movieyear", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=labels["year"],
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movies_by_year(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        year: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse movies from a specific year."""
        children: list[BrowseMediaSource] = []

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Movie",
            recursive=True,
            years=year,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        page_more = has_more_pages(result, start_index)
        items = result.get("Items", [])

        for item in items:
            children.append(self._item_to_browse_media_source(coordinator, item))

        children.extend(
            await self._async_page_nodes(
                coordinator,
                "movieyearitems",
                f"{library_id}/{year}",
                start_index,
                page_more,
                "video/",
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(
                coordinator.server_id, "movieyearitems", f"{library_id}/{year}"
            ),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=year,
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movie_decades(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse movies by decade."""
        decades = [
            "2020s",
            "2010s",
            "2000s",
            "1990s",
            "1980s",
            "1970s",
            "1960s",
            "1950s",
            "1940s",
            "1930s",
            "1920s",
        ]
        children: list[BrowseMediaSource] = []

        for decade in decades:
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(
                        coordinator.server_id,
                        "moviedecadeitems",
                        f"{library_id}/{decade}",
                    ),
                    media_class=MediaClass.DIRECTORY,
                    media_content_type="video/",
                    title=decade,
                    can_play=False,
                    can_expand=True,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "moviedecade", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=await async_browse_title(self.hass, "decade"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movies_by_decade(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        decade: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse movies from a specific decade."""
        children: list[BrowseMediaSource] = []

        # Parse decade to get year range
        start_year = int(decade[:-1])
        years_param = ",".join(str(y) for y in range(start_year, start_year + 10))

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Movie",
            recursive=True,
            years=years_param,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        page_more = has_more_pages(result, start_index)
        for item in result.get("Items", []):
            children.append(self._item_to_browse_media_source(coordinator, item))

        children.extend(
            await self._async_page_nodes(
                coordinator,
                "moviedecadeitems",
                f"{library_id}/{decade}",
                start_index,
                page_more,
                "video/",
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(
                coordinator.server_id, "moviedecadeitems", f"{library_id}/{decade}"
            ),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=decade,
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movie_genres(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse movie genres."""
        children: list[BrowseMediaSource] = []

        genres = await coordinator.client.async_get_genres(
            user_id, parent_id=library_id, include_item_types="Movie"
        )
        labels = await async_browse_labels(self.hass)
        for genre in genres:
            genre_id = genre.get("Id", "")
            genre_name = genre.get("Name", labels["unknown"])
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(
                        coordinator.server_id,
                        "moviegenreitems",
                        f"{library_id}/{genre_id}",
                    ),
                    media_class=MediaClass.GENRE,
                    media_content_type="video/",
                    title=genre_name,
                    can_play=False,
                    can_expand=True,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "moviegenre", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=labels["genre"],
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movies_by_genre(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        genre_id: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse movies in a specific genre."""
        children: list[BrowseMediaSource] = []

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Movie",
            recursive=True,
            genre_ids=genre_id,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        page_more = has_more_pages(result, start_index)
        for item in result.get("Items", []):
            children.append(self._item_to_browse_media_source(coordinator, item))

        children.extend(
            await self._async_page_nodes(
                coordinator,
                "moviegenreitems",
                f"{library_id}/{genre_id}",
                start_index,
                page_more,
                "video/",
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(
                coordinator.server_id, "moviegenreitems", f"{library_id}/{genre_id}"
            ),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=await async_browse_title(self.hass, "genre"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movie_collections(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse movie collections (BoxSets)."""
        children: list[BrowseMediaSource] = []

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="BoxSet",
            recursive=True,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        page_more = has_more_pages(result, start_index)
        for item in result.get("Items", []):
            children.append(
                self._item_to_browse_media_source(coordinator, item, content_type="collection")
            )

        children.extend(
            await self._async_page_nodes(
                coordinator, "moviecollection", library_id, start_index, page_more, "video/"
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "moviecollection", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=await async_browse_title(self.hass, "collections"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movie_studios(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse movie studios."""
        children: list[BrowseMediaSource] = []

        studios = await coordinator.client.async_get_studios(
            user_id, parent_id=library_id, include_item_types="Movie"
        )
        labels = await async_browse_labels(self.hass)
        for studio in studios:
            studio_id = studio.get("Id", "")
            studio_name = studio.get("Name", labels["unknown"])
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(
                        coordinator.server_id,
                        "moviestudioitems",
                        f"{library_id}/{studio_id}",
                    ),
                    media_class=MediaClass.DIRECTORY,
                    media_content_type="video/",
                    title=studio_name,
                    can_play=False,
                    can_expand=True,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "moviestudio", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=labels["studio"],
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movies_by_studio(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        studio_id: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse movies from a specific studio."""
        children: list[BrowseMediaSource] = []

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Movie",
            recursive=True,
            studio_ids=studio_id,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        page_more = has_more_pages(result, start_index)
        for item in result.get("Items", []):
            children.append(self._item_to_browse_media_source(coordinator, item))

        children.extend(
            await self._async_page_nodes(
                coordinator,
                "moviestudioitems",
                f"{library_id}/{studio_id}",
                start_index,
                page_more,
                "video/",
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(
                coordinator.server_id, "moviestudioitems", f"{library_id}/{studio_id}"
            ),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=await async_browse_title(self.hass, "studio"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    # ==================== TV Library Browsing ====================

    async def _async_browse_tv_library(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse TV library categories."""
        labels = await async_browse_labels(self.hass)
        categories = [
            ("A-Z", "tvaz", MediaClass.DIRECTORY),
            (labels["year"], "tvyear", MediaClass.DIRECTORY),
            (labels["decade"], "tvdecade", MediaClass.DIRECTORY),
            (labels["genre"], "tvgenre", MediaClass.DIRECTORY),
            (labels["studio"], "tvstudio", MediaClass.DIRECTORY),
            (
                await async_flat_library_title(self.hass, "allseries"),
                "allseries",
                MediaClass.DIRECTORY,
            ),
        ]

        children: list[BrowseMediaSource] = []
        for title, content_type, media_class in categories:
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(coordinator.server_id, content_type, library_id),
                    media_class=media_class,
                    media_content_type="video/",
                    title=title,
                    can_play=False,
                    can_expand=True,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "tvlibrary", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=labels["tv_shows"],
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_az(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse TV shows A-Z menu."""
        letters = [*"ABCDEFGHIJKLMNOPQRSTUVWXYZ", "#"]
        children: list[BrowseMediaSource] = []

        for letter in letters:
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(
                        coordinator.server_id, "tvazletter", f"{library_id}/{letter}"
                    ),
                    media_class=MediaClass.DIRECTORY,
                    media_content_type="video/",
                    title=letter,
                    can_play=False,
                    can_expand=True,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "tvaz", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title="A-Z",
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_by_letter(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        letter: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse TV shows starting with a letter."""
        children: list[BrowseMediaSource] = []

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Series",
            recursive=True,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
            **letter_filter(letter),
        )
        page_more = has_more_pages(result, start_index)
        for item in result.get("Items", []):
            children.append(
                self._item_to_browse_media_source(coordinator, item, content_type="series")
            )

        children.extend(
            await self._async_page_nodes(
                coordinator,
                "tvazletter",
                f"{library_id}/{letter}",
                start_index,
                page_more,
                "video/",
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(
                coordinator.server_id, "tvazletter", f"{library_id}/{letter}"
            ),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=letter,
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_years(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse available years for TV shows."""
        children: list[BrowseMediaSource] = []

        years = await coordinator.client.async_get_years(
            user_id, parent_id=library_id, include_item_types="Series"
        )

        labels = await async_browse_labels(self.hass)
        for year_item in years:
            year_name = year_item.get("Name", labels["unknown"])
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(
                        coordinator.server_id,
                        "tvyearitems",
                        f"{library_id}/{year_name}",
                    ),
                    media_class=MediaClass.DIRECTORY,
                    media_content_type="video/",
                    title=year_name,
                    can_play=False,
                    can_expand=True,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "tvyear", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=labels["year"],
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_by_year(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        year: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse TV shows from a specific year."""
        children: list[BrowseMediaSource] = []

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Series",
            recursive=True,
            years=year,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        page_more = has_more_pages(result, start_index)
        items = result.get("Items", [])

        for item in items:
            children.append(
                self._item_to_browse_media_source(coordinator, item, content_type="series")
            )

        children.extend(
            await self._async_page_nodes(
                coordinator, "tvyearitems", f"{library_id}/{year}", start_index, page_more, "video/"
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(
                coordinator.server_id, "tvyearitems", f"{library_id}/{year}"
            ),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=year,
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_decades(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse TV shows by decade."""
        decades = [
            "2020s",
            "2010s",
            "2000s",
            "1990s",
            "1980s",
            "1970s",
            "1960s",
            "1950s",
        ]
        children: list[BrowseMediaSource] = []

        for decade in decades:
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(
                        coordinator.server_id, "tvdecadeitems", f"{library_id}/{decade}"
                    ),
                    media_class=MediaClass.DIRECTORY,
                    media_content_type="video/",
                    title=decade,
                    can_play=False,
                    can_expand=True,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "tvdecade", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=await async_browse_title(self.hass, "decade"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_by_decade(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        decade: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse TV shows from a specific decade."""
        children: list[BrowseMediaSource] = []

        start_year = int(decade[:-1])
        years_param = ",".join(str(y) for y in range(start_year, start_year + 10))

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Series",
            recursive=True,
            years=years_param,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        page_more = has_more_pages(result, start_index)
        for item in result.get("Items", []):
            children.append(
                self._item_to_browse_media_source(coordinator, item, content_type="series")
            )

        children.extend(
            await self._async_page_nodes(
                coordinator,
                "tvdecadeitems",
                f"{library_id}/{decade}",
                start_index,
                page_more,
                "video/",
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(
                coordinator.server_id, "tvdecadeitems", f"{library_id}/{decade}"
            ),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=decade,
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_genres(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse TV show genres."""
        children: list[BrowseMediaSource] = []

        genres = await coordinator.client.async_get_genres(
            user_id, parent_id=library_id, include_item_types="Series"
        )
        labels = await async_browse_labels(self.hass)
        for genre in genres:
            genre_id = genre.get("Id", "")
            genre_name = genre.get("Name", labels["unknown"])
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(
                        coordinator.server_id,
                        "tvgenreitems",
                        f"{library_id}/{genre_id}",
                    ),
                    media_class=MediaClass.GENRE,
                    media_content_type="video/",
                    title=genre_name,
                    can_play=False,
                    can_expand=True,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "tvgenre", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=labels["genre"],
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_by_genre(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        genre_id: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse TV shows in a specific genre."""
        children: list[BrowseMediaSource] = []

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Series",
            recursive=True,
            genre_ids=genre_id,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        page_more = has_more_pages(result, start_index)
        for item in result.get("Items", []):
            children.append(
                self._item_to_browse_media_source(coordinator, item, content_type="series")
            )

        children.extend(
            await self._async_page_nodes(
                coordinator,
                "tvgenreitems",
                f"{library_id}/{genre_id}",
                start_index,
                page_more,
                "video/",
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(
                coordinator.server_id, "tvgenreitems", f"{library_id}/{genre_id}"
            ),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=await async_browse_title(self.hass, "genre"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_studios(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse TV studios/networks."""
        children: list[BrowseMediaSource] = []

        studios = await coordinator.client.async_get_studios(
            user_id, parent_id=library_id, include_item_types="Series"
        )
        labels = await async_browse_labels(self.hass)
        for studio in studios:
            studio_id = studio.get("Id", "")
            studio_name = studio.get("Name", labels["unknown"])
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(
                        coordinator.server_id,
                        "tvstudioitems",
                        f"{library_id}/{studio_id}",
                    ),
                    media_class=MediaClass.DIRECTORY,
                    media_content_type="video/",
                    title=studio_name,
                    can_play=False,
                    can_expand=True,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "tvstudio", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=labels["studio"],
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_by_studio(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        studio_id: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse TV shows from a specific studio/network."""
        children: list[BrowseMediaSource] = []

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Series",
            recursive=True,
            studio_ids=studio_id,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        page_more = has_more_pages(result, start_index)
        for item in result.get("Items", []):
            children.append(
                self._item_to_browse_media_source(coordinator, item, content_type="series")
            )

        children.extend(
            await self._async_page_nodes(
                coordinator,
                "tvstudioitems",
                f"{library_id}/{studio_id}",
                start_index,
                page_more,
                "video/",
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(
                coordinator.server_id, "tvstudioitems", f"{library_id}/{studio_id}"
            ),
            media_class=MediaClass.DIRECTORY,
            media_content_type="video/",
            title=await async_browse_title(self.hass, "studio"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    # =========================================================================
    # Music Library Browsing Methods
    # =========================================================================

    async def _async_browse_music_library(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse a music library - show category menu.

        Music libraries show categories (Artists, Albums, Genres, Playlists)
        to organize large collections effectively.

        Args:
            coordinator: The server's coordinator.
            library_id: The music library ID.

        Returns:
            BrowseMediaSource with categories as children.
        """
        labels = await async_browse_labels(self.hass)
        categories = [
            (labels["artists"], "musicartists", MediaClass.DIRECTORY),
            (labels["albums"], "musicalbums", MediaClass.DIRECTORY),
            (labels["genres"], "musicgenres", MediaClass.DIRECTORY),
            (labels["playlists"], "musicplaylists", MediaClass.PLAYLIST),
        ]

        children: list[BrowseMediaSource] = []
        for title, content_type, media_class in categories:
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(coordinator.server_id, content_type, library_id),
                    media_class=media_class,
                    media_content_type="audio/",
                    title=title,
                    can_play=False,
                    can_expand=True,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "musiclibrary", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="audio/",
            title=labels["music_library"],
            can_play=False,
            can_expand=True,
            children=children,
        )

    def _build_letter_menu(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        content_type: str,
        library_id: str,
    ) -> list[BrowseMediaSource]:
        """Build A-Z letter menu for large library navigation.

        Args:
            coordinator: The server's coordinator.
            content_type: The content type prefix (e.g., 'musicartistletter').
            library_id: The library ID.

        Returns:
            List of BrowseMediaSource items for # and A-Z letters.
        """
        letters = ["#"] + [chr(i) for i in range(ord("A"), ord("Z") + 1)]
        children: list[BrowseMediaSource] = []

        for letter in letters:
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(
                        coordinator.server_id, content_type, f"{library_id}/{letter}"
                    ),
                    media_class=MediaClass.DIRECTORY,
                    media_content_type="audio/",
                    title=letter,
                    can_play=False,
                    can_expand=True,
                )
            )

        return children

    async def _async_browse_music_artists(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse music artists category - show A-Z letter menu.

        Args:
            coordinator: The server's coordinator.
            library_id: The music library ID.

        Returns:
            BrowseMediaSource with A-Z letters as children.
        """
        children = self._build_letter_menu(coordinator, "musicartistletter", library_id)

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "musicartists", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="audio/",
            title=await async_browse_title(self.hass, "artists"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_artists_by_letter(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        letter: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse artists starting with a specific letter (issue #431 pages past 100).

        Args:
            coordinator: The server's coordinator.
            library_id: The music library ID.
            letter: The letter to filter by (# for numbers/symbols).
            start_index: StartIndex of the page to show.

        Returns:
            BrowseMediaSource with one page of artists and navigation nodes.
        """
        children: list[BrowseMediaSource] = []

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="MusicArtist",
            recursive=True,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
            **letter_filter(letter),
        )
        validate_browse_items(result)
        items = result.get("Items", [])
        page_more = has_more_pages(result, start_index)

        for item in items:
            children.append(
                self._item_to_browse_media_source(coordinator, item, content_type="artist")
            )

        base_id = f"{library_id}/{letter}"
        children.extend(
            await self._async_page_nodes(
                coordinator, "musicartistletter", base_id, start_index, page_more, "audio/"
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "musicartistletter", base_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="audio/",
            title=await async_browse_title(self.hass, "artists_partition", partition=letter),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_music_albums(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse music albums category - show A-Z letter menu.

        Args:
            coordinator: The server's coordinator.
            library_id: The music library ID.

        Returns:
            BrowseMediaSource with A-Z letters as children.
        """
        children = self._build_letter_menu(coordinator, "musicalbumletter", library_id)

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "musicalbums", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="audio/",
            title=await async_browse_title(self.hass, "albums"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_albums_by_letter(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        letter: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse albums starting with a specific letter (issue #431 pages past 100).

        Args:
            coordinator: The server's coordinator.
            library_id: The music library ID.
            letter: The letter to filter by.
            start_index: StartIndex of the page to show.

        Returns:
            BrowseMediaSource with one page of albums and navigation nodes.
        """
        children: list[BrowseMediaSource] = []

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="MusicAlbum",
            recursive=True,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
            **letter_filter(letter),
        )
        validate_browse_items(result)
        items = result.get("Items", [])
        page_more = has_more_pages(result, start_index)

        for item in items:
            children.append(
                self._item_to_browse_media_source(coordinator, item, content_type="album")
            )

        base_id = f"{library_id}/{letter}"
        children.extend(
            await self._async_page_nodes(
                coordinator, "musicalbumletter", base_id, start_index, page_more, "audio/"
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "musicalbumletter", base_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="audio/",
            title=await async_browse_title(self.hass, "albums_partition", partition=letter),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_music_genres(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
    ) -> BrowseMediaSource:
        """Browse music genres.

        Args:
            coordinator: The server's coordinator.
            library_id: The music library ID.

        Returns:
            BrowseMediaSource with genres as children.
        """
        children: list[BrowseMediaSource] = []

        genres = await coordinator.client.async_get_music_genres(user_id, library_id)

        for genre in genres:
            children.append(
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=build_identifier(
                        coordinator.server_id, "musicgenreitems", f"{library_id}/{genre['Id']}"
                    ),
                    media_class=MediaClass.GENRE,
                    media_content_type="audio/",
                    title=genre["Name"],
                    can_play=False,
                    can_expand=True,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "musicgenres", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="audio/",
            title=await async_browse_title(self.hass, "genres"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_genre_items(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        genre_id: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse items in a music genre.

        Args:
            coordinator: The server's coordinator.
            library_id: The music library ID.
            genre_id: The genre ID.

        Returns:
            BrowseMediaSource with albums in the genre as children.
        """
        children: list[BrowseMediaSource] = []

        # Fetch albums with this genre
        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="MusicAlbum",
            recursive=True,
            genre_ids=genre_id,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        page_more = has_more_pages(result, start_index)
        items = result.get("Items", [])

        for item in items:
            children.append(
                self._item_to_browse_media_source(coordinator, item, content_type="album")
            )

        children.extend(
            await self._async_page_nodes(
                coordinator,
                "musicgenreitems",
                f"{library_id}/{genre_id}",
                start_index,
                page_more,
                "audio/",
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(
                coordinator.server_id, "musicgenreitems", f"{library_id}/{genre_id}"
            ),
            media_class=MediaClass.GENRE,
            media_content_type="audio/",
            title=await async_browse_title(self.hass, "genre"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_music_playlists(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        library_id: str,
        *,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse music playlists.

        Args:
            coordinator: The server's coordinator.
            user_id: The user ID for API calls.
            library_id: The music library ID.
            start_index: StartIndex of the page to show.

        Returns:
            BrowseMediaSource with playlists as children.
        """
        children: list[BrowseMediaSource] = []

        result = await coordinator.client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Playlist",
            recursive=True,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        validate_browse_items(result)
        items = result.get("Items", [])

        for item in items:
            children.append(
                self._item_to_browse_media_source(coordinator, item, content_type="playlist")
            )

        children.extend(
            await self._async_page_nodes(
                coordinator,
                "musicplaylists",
                library_id,
                start_index,
                has_more_pages(result, start_index),
                "audio/",
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, "musicplaylists", library_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type="audio/",
            title=await async_browse_title(self.hass, "playlists"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_container(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        content_type: str,
        item_id: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse a playlist or collection into its own children (issue #354).

        A playlist lists its playlist items; a collection (BoxSet) lists its
        collection items. Each child keeps its own type, so playable, expandable
        and MIME flags are accurate for mixed media. A genuinely empty container
        yields no children rather than a dead tile.

        Args:
            coordinator: The server's coordinator.
            content_type: "playlist" for a playlist, "collection" or "boxset" for a collection.
            item_id: The playlist or collection ID.

        Returns:
            BrowseMediaSource whose children are the container's items.
        """
        children: list[BrowseMediaSource] = []

        if content_type == "playlist":
            items = await coordinator.client.async_get_playlist_items(
                user_id, item_id, start_index=start_index, limit=BROWSE_PAGE_SIZE + 1
            )
        else:
            items = await coordinator.client.async_get_collection_items(
                user_id, item_id, start_index=start_index, limit=BROWSE_PAGE_SIZE + 1
            )

        page_more = len(items) > BROWSE_PAGE_SIZE
        for item in items[:BROWSE_PAGE_SIZE]:
            children.append(self._item_to_browse_media_source(coordinator, item))

        is_playlist = content_type == "playlist"
        media_content_type = "audio/" if is_playlist else "video/"
        children.extend(
            await self._async_page_nodes(
                coordinator, content_type, item_id, start_index, page_more, media_content_type
            )
        )
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, content_type, item_id),
            media_class=MediaClass.PLAYLIST if is_playlist else MediaClass.DIRECTORY,
            media_content_type=media_content_type,
            title=await async_browse_title(self.hass, "playlist" if is_playlist else "collection"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_item(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        user_id: str,
        content_type: str,
        item_id: str,
        start_index: int = 0,
    ) -> BrowseMediaSource:
        """Browse an item's children (e.g., series seasons, album tracks).

        Args:
            coordinator: The server's coordinator.
            content_type: The content type.
            item_id: The item ID to browse.
            start_index: StartIndex of the page to show (season and folder paths).

        Returns:
            Browse result with item children and navigation nodes.
        """
        children: list[BrowseMediaSource] = []
        page_more = False

        if content_type == "series":
            # Get seasons
            seasons = await coordinator.client.async_get_seasons(user_id, item_id)
            for season in seasons:
                season_browse = self._item_to_browse_media_source(
                    coordinator, season, content_type="season"
                )
                children.append(season_browse)
        elif content_type == "season":
            # Get episodes - item_id here is the season ID
            # We need the series ID from the season
            result = await coordinator.client.async_get_items(
                user_id,
                parent_id=item_id,
                include_item_types="Episode",
                limit=BROWSE_PAGE_SIZE,
                start_index=start_index,
            )
            page_more = has_more_pages(result, start_index)
            for episode in result.get("Items", []):
                ep_browse = self._item_to_browse_media_source(coordinator, episode)
                children.append(ep_browse)
        elif content_type == "artist":
            # Get albums for this artist
            albums = await coordinator.client.async_get_artist_albums(user_id, item_id)
            for album in albums:
                album_browse = self._item_to_browse_media_source(
                    coordinator, album, content_type="album"
                )
                children.append(album_browse)
        else:
            # Generic fallback for folders, albums and other expandable types.
            # Folders and albums page (issue #431); other types keep the unbounded call.
            if content_type in ("folder", "album"):
                result = await coordinator.client.async_get_items(
                    user_id,
                    parent_id=item_id,
                    limit=BROWSE_PAGE_SIZE,
                    start_index=start_index,
                )
                page_more = has_more_pages(result, start_index)
            else:
                result = await coordinator.client.async_get_items(
                    user_id,
                    parent_id=item_id,
                )
            for child_item in result.get("Items", []):
                child_browse = self._item_to_browse_media_source(coordinator, child_item)
                children.append(child_browse)

        # Determine appropriate media content type for the container
        # Use MIME type prefixes so audio devices can filter properly
        is_audio_container = content_type in (
            "album",
            "artist",
            "musicalbum",
            "musicartist",
            "playlist",
            "track",
        )
        container_media_type = "audio/" if is_audio_container else "video/"

        if content_type in ("season", "folder", "album"):
            children.extend(
                await self._async_page_nodes(
                    coordinator,
                    content_type,
                    item_id,
                    start_index,
                    page_more,
                    container_media_type,
                )
            )

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, content_type, item_id),
            media_class=MediaClass.DIRECTORY,
            media_content_type=container_media_type,
            title=await async_browse_title(
                self.hass, _ITEM_ROUTE_LABELS.get(content_type.lower(), "folder")
            ),
            can_play=False,
            can_expand=True,
            children=children,
        )

    def _item_to_browse_media_source(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        item: EmbyBrowseItem,
        content_type: str | None = None,
    ) -> BrowseMediaSource:
        """Convert Emby item to BrowseMediaSource.

        Args:
            coordinator: The server's coordinator.
            item: The Emby item dictionary.
            content_type: Override content type.

        Returns:
            BrowseMediaSource for the item.
        """
        item_id = item["Id"]
        item_name = item["Name"]
        item_type = item["Type"].lower()

        if content_type is None:
            content_type = item_type

        # Issue #354: the shared mapping (browse.py) decides playable and expandable,
        # so the media source and the media player always agree. A container is
        # expandable and never played directly, so a playlist or collection tile opens.
        can_expand = can_expand_emby_type(item_type)
        can_play = can_play_emby_type(item_type) and not can_expand

        media_class = self._get_media_class_for_type(item_type)
        # Use MIME type prefixes so audio devices can filter properly
        # Cast and similar players filter with item.media_content_type.startswith("audio/")
        # Issue #354: a mixed playlist marks each child by its own type; a playlist
        # tile itself stays audio/ so audio-only devices still offer it.
        is_audio = item_type in ("audio", "album", "musicalbum", "musicartist", "playlist")
        media_content_type = "audio/" if is_audio else "video/"

        _LOGGER.debug(
            "Browse item: name=%s, item_type=%s, content_type=%s, media_content_type=%s",
            item_name,
            item_type,
            content_type,
            media_content_type,
        )

        thumbnail: str | None = None
        image_tags = item.get("ImageTags")
        if image_tags is not None and image_tags.get("Primary"):
            thumbnail = coordinator.get_image_url(item_id)

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=build_identifier(coordinator.server_id, content_type, item_id),
            media_class=media_class,
            media_content_type=media_content_type,
            title=item_name,
            can_play=can_play,
            can_expand=can_expand,
            thumbnail=thumbnail,
        )

    def _get_media_class_for_collection(self, collection_type: str) -> MediaClass:
        """Get media class for collection type.

        Args:
            collection_type: The Emby collection type.

        Returns:
            Appropriate MediaClass.
        """
        mapping: dict[str, MediaClass] = {
            "movies": MediaClass.DIRECTORY,
            "tvshows": MediaClass.TV_SHOW,
            "music": MediaClass.MUSIC,
            "homevideos": MediaClass.VIDEO,
            "photos": MediaClass.IMAGE,
        }
        return mapping.get(collection_type, MediaClass.DIRECTORY)

    def _get_media_class_for_type(self, item_type: str) -> MediaClass:
        """Get media class for item type.

        Args:
            item_type: The Emby item type.

        Returns:
            Appropriate MediaClass.
        """
        mapping: dict[str, MediaClass] = {
            "movie": MediaClass.MOVIE,
            "series": MediaClass.TV_SHOW,
            "season": MediaClass.SEASON,
            "episode": MediaClass.EPISODE,
            "audio": MediaClass.TRACK,
            "album": MediaClass.ALBUM,
            "musicvideo": MediaClass.VIDEO,
            "folder": MediaClass.DIRECTORY,
        }
        return mapping.get(item_type, MediaClass.VIDEO)

    # =========================================================================
    # Transcoding Support Methods (Phase 13.5)
    # =========================================================================

    def _select_media_source(
        self,
        media_sources: list[MediaSourceInfo],
    ) -> MediaSourceInfo:
        """Select the best media source from available options.

        Priority order:
        1. Direct Play (most efficient, no server processing)
        2. Direct Stream (efficient, minimal processing)
        3. Transcoding (least efficient, requires server resources)

        Args:
            media_sources: List of available media sources.

        Returns:
            The selected media source.

        Raises:
            ValueError: If no media sources are available.
        """
        if not media_sources:
            raise ValueError("No media sources available")

        # Priority 1: Prefer direct play
        for source in media_sources:
            if source.get("SupportsDirectPlay"):
                return source

        # Priority 2: Prefer direct stream
        for source in media_sources:
            if source.get("SupportsDirectStream"):
                return source

        # Priority 3: Fall back to transcoding
        for source in media_sources:
            if source.get("SupportsTranscoding"):
                return source

        # Return first source if nothing matches (shouldn't happen)
        return media_sources[0]

    def _get_device_profile(
        self,
        coordinator: EmbyDataUpdateCoordinator,
    ) -> DeviceProfile:
        """Get device profile from config or use default.

        Args:
            coordinator: The coordinator with config entry.

        Returns:
            DeviceProfile to use for playback info requests.
        """
        # Get profile name from options
        profile_name = coordinator.config_entry.options.get("transcoding_profile", "universal")

        # Use get_device_profile which handles unknown names
        return get_device_profile(profile_name)

    async def async_resolve_media(
        self,
        item: MediaSourceItem,
    ) -> PlayMedia:
        """Resolve media item to a playable URL.

        Args:
            item: The media source item to resolve.

        Returns:
            PlayMedia with URL and MIME type.

        Raises:
            Unresolvable: If the item cannot be resolved.
        """
        if item.identifier is None:
            raise Unresolvable("No identifier provided")

        server_id, content_type, item_id = parse_identifier(item.identifier)

        if content_type == TRACKS_ROUTE:
            coordinator = self._get_coordinator(server_id)
            labels = await async_track_labels(self.hass)
            if coordinator is None or item_id is None:
                raise Unresolvable(labels["stale"])
            try:
                user_id = await async_require_browse_profile(coordinator, self.hass)
                browser = TrackBrowser(self.hass, coordinator, user_id, labels)
                return await browser.resolve(
                    item_id, self.register_session, web_browser=item.target_media_player is None
                )
            except BrowseError as err:
                raise Unresolvable(str(err)) from err
            except EmbyError as err:
                raise Unresolvable(labels["stale"]) from err

        if content_type in VIRTUAL_FOLDERS or content_type in FLAT_LIBRARY_FOLDERS:
            raise Unresolvable("Browse folders are not playable")
        if content_type is None or item_id is None:
            raise Unresolvable(f"Invalid identifier format: {item.identifier}")
        if "/page/" in item_id:
            raise Unresolvable("Browse pages are not playable")

        coordinator = self._get_coordinator(server_id)
        if coordinator is None:
            raise Unresolvable(f"Server {server_id} not found")

        # Generate stream URL based on content type
        if content_type in ("track", "audio"):
            # Emby's universal audio endpoint requires a valid user even with
            # no active playback or controllable clients.
            try:
                user_id = await async_require_browse_profile(coordinator, self.hass)
                if get_configured_user_id(coordinator.config_entry) != user_id:
                    raise await async_browse_error(self.hass, "browse_profile_unverified")
            except BrowseError as err:
                raise Unresolvable(str(err)) from err

            device_id = get_ha_device_id(self.hass)
            play_session_id = generate_play_session_id()

            params = {
                "DeviceId": device_id,
                "Container": "mp3,aac,m4a,flac,ogg",
                "TranscodingContainer": "mp3",
                "AudioCodec": "mp3",
                "PlaySessionId": play_session_id,
                "UserId": user_id,
            }
            max_audio_bitrate = coordinator.config_entry.options.get(CONF_MAX_AUDIO_BITRATE)
            if max_audio_bitrate:
                # Issue #345: the configured audio bitrate (kbps) caps the request in bps.
                params["MaxAudioBitRate"] = str(int(max_audio_bitrate) * 1000)
            url = coordinator.get_stream_url("audio", item_id, params)
            mime_type = "audio/mpeg"

            # Register session for cleanup tracking, owned by this entry (#347)
            self.register_session(coordinator.config_entry.entry_id, play_session_id, device_id)
        else:
            # Issue #345: negotiate with PlaybackInfo using the configured settings.
            # Issue #401: scope video to the configured user, never a session user.
            configured_user_id = get_configured_user_id(coordinator.config_entry)
            options = coordinator.config_entry.options
            direct_play = bool(options.get(CONF_DIRECT_PLAY, DEFAULT_DIRECT_PLAY))
            container = str(options.get(CONF_VIDEO_CONTAINER, DEFAULT_VIDEO_CONTAINER))
            max_video_bitrate = options.get(CONF_MAX_VIDEO_BITRATE)

            source, video_session_id, direct = await self._async_negotiate_video(
                coordinator,
                item_id,
                configured_user_id or "",
                direct_play=direct_play,
                max_video_bitrate=max_video_bitrate,
                item_label=item.identifier,
            )

            video_params = {"Container": container}
            source_id = source.get("Id")
            if source_id is not None and is_valid_media_source_id(source_id):
                video_params["MediaSourceId"] = source_id
            if direct:
                video_params["Static"] = "true"
            else:
                video_params["Static"] = "false"
                if container == "mp4":
                    # Request browser-compatible codecs instead of Emby's defaults (#679).
                    video_params.update(VideoCodec="h264", AudioCodec="aac")
                    runtime = source.get("RunTimeTicks")
                    if type(runtime) is int and 0 < runtime <= MAX_RUNTIME_TICKS:
                        video_params[MP4_DURATION_PARAM] = str(runtime)
                if max_video_bitrate is not None:
                    video_params["MaxStreamingBitrate"] = str(int(max_video_bitrate) * 1000)
            if configured_user_id:
                video_params["UserId"] = configured_user_id
            if video_session_id:
                video_params["PlaySessionId"] = video_session_id
                self.register_session(
                    coordinator.config_entry.entry_id,
                    video_session_id,
                    get_ha_device_id(self.hass),
                )

            if not direct and container == "mp4" and item.target_media_player is None:
                hls = resolve_browser_hls(
                    self.hass,
                    coordinator,
                    item_id,
                    source.get("RunTimeTicks"),
                    {**video_params, "DeviceId": get_ha_device_id(self.hass)},
                )
                if hls is not None:
                    return hls

            # Issue #345 review: a direct stream serves the original file, so its MIME
            # follows the source container. A transcode serves the configured container.
            if direct:
                source_container = source.get("Container")
                if not source_container:
                    _LOGGER.warning(
                        "Source container missing for %s; using configured container %s",
                        item.identifier,
                        container,
                    )
                    source_container = container
                source_container = str(source_container)
                if source_container in VIDEO_CONTAINER_MIME:
                    video_params["Container"] = source_container
                mime_type = _mime_for_container(source_container, item.identifier or "")
            else:
                mime_type = _mime_for_container(container, item.identifier or "")
            url = coordinator.get_stream_url("video", item_id, video_params)

        return PlayMedia(url=url, mime_type=mime_type)

    async def _async_negotiate_video(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        item_id: str,
        user_id: str,
        *,
        direct_play: bool,
        max_video_bitrate: int | None,
        item_label: str,
    ) -> tuple[MediaSourceInfo, str | None, bool]:
        """Ask Emby which media source can play, honouring the configured settings.

        A source is played directly only when direct play is enabled, the source
        supports it, and its bitrate is within the configured cap. Otherwise the
        source must be transcodable, and the transcode is requested with the
        configured bitrate and container.

        Args:
            coordinator: The owning server coordinator.
            item_id: The video item ID.
            user_id: Configured user ID, or empty for an unscoped entry.
            direct_play: Whether direct play is enabled in the entry options.
            max_video_bitrate: Configured max video bitrate in kbps, or None.
            item_label: The media identifier, used in error messages.

        Returns:
            The selected media source, the PlaySessionId from Emby (if any), and
            whether the chosen request is a direct stream (True) or a transcode.

        Raises:
            Unresolvable: If PlaybackInfo fails or no source can be played with
                the configured settings. The message names the unsupported media.
        """
        cap_bps = int(max_video_bitrate) * 1000 if max_video_bitrate else None
        try:
            info = await coordinator.client.async_get_playback_info(
                item_id,
                user_id,
                device_profile=self._get_device_profile(coordinator),
                max_streaming_bitrate=cap_bps,
                enable_direct_play=direct_play,
                enable_direct_stream=direct_play,
                enable_transcoding=True,
            )
        except EmbyError as err:
            raise Unresolvable(
                f"Could not negotiate playback for unsupported media {item_label}: {err}"
            ) from err

        sources = list(info.get("MediaSources", []))
        play_session_id = info.get("PlaySessionId")

        def _within_cap(source: MediaSourceInfo) -> bool:
            bitrate = source.get("Bitrate")
            return cap_bps is None or bitrate is None or int(bitrate) <= cap_bps

        direct_sources = [
            source
            for source in sources
            if direct_play
            and (source.get("SupportsDirectPlay") or source.get("SupportsDirectStream"))
            and _within_cap(source)
        ]
        if direct_sources:
            return self._select_media_source(direct_sources), play_session_id, True

        transcodable = [source for source in sources if source.get("SupportsTranscoding")]
        if transcodable:
            return transcodable[0], play_session_id, False

        cap_note = f", max video bitrate {max_video_bitrate} kbps" if cap_bps else ""
        reason = info.get("ErrorCode", "no playable media source")
        raise Unresolvable(
            f"Unsupported media {item_label}: no source can be played with the configured "
            f"settings (direct play {'on' if direct_play else 'off'}{cap_note}); "
            f"transcoding is not available for it: {reason}"
        )
