"""Media player platform for Emby integration."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from homeassistant.components.media_player import (
    MediaClass,
    MediaPlayerEnqueue,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    RepeatMode,
)
from homeassistant.components.media_player.browse_media import (
    BrowseMedia,
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.components.media_player.errors import BrowseError
from homeassistant.components.media_source.const import URI_SCHEME
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .browse import (
    BROWSE_PAGE_SIZE,
    FLAT_LIBRARY_FOLDERS,
    PLAYER_PAGE_ROUTE,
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
    decode_content_id,
    emby_type_to_media_class,
    emby_types_for_search,
    encode_content_id,
    has_next_page,
    is_browse_decade,
    letter_filter,
    parse_browse_offset,
    require_current_browse_profile,
    validate_browse_items,
)
from .entity import EmbyEntity
from .exceptions import EmbyError
from .media_source import parse_identifier
from .models import MediaType as EmbyMediaType

if TYPE_CHECKING:
    from .const import EmbyConfigEntry, EmbyLibraryItem, EmbyPerson

from .const import DOMAIN, EmbyBrowseItem, get_configured_user_id
from .coordinator import SESSION_DISCOVERY_CONTEXT, EmbyDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

# Native Emby IDs are opaque tokens, not routes or comma-separated lists.
_PLAY_ITEM_ID = re.compile(r"[A-Za-z0-9_-]+")
_PLAY_ROUTE_ID_COUNTS = {"item": 1, "album": 1, "playlist": 1, "season": 2, "resume_series": 1}


def _series_episode_progress(item: object, series_id: str) -> tuple[str, int, bool]:
    """Verify the identity and profile progress required to dispatch one episode."""
    if (
        not isinstance(item, dict)
        or item.get("Type") != "Episode"
        or item.get("SeriesId") != series_id
    ):
        raise HomeAssistantError("Emby returned an invalid episode for this series")
    item_id: object = item.get("Id")
    if not isinstance(item_id, str) or not _PLAY_ITEM_ID.fullmatch(item_id):
        raise HomeAssistantError("Emby returned an invalid episode ID for this series")
    user_data: object = item.get("UserData")
    if not isinstance(user_data, dict):
        raise HomeAssistantError("Emby returned invalid progress for a series episode")
    played: object = user_data.get("Played")
    ticks: object = user_data.get("PlaybackPositionTicks")
    runtime: object = item.get("RunTimeTicks")
    if (
        not isinstance(played, bool)
        or type(ticks) is not int
        or ticks < 0
        or (not played and type(runtime) is int and runtime > 0 and ticks >= runtime)
    ):
        raise HomeAssistantError("Emby returned invalid progress for a series episode")
    return item_id, ticks, played


# Limit concurrent service calls to prevent overwhelming the Emby server
# Value of 1 means only one service action at a time per entity
# This is required for Home Assistant Integration Quality Scale Silver tier
PARALLEL_UPDATES = 1

# Map Emby media types to HA media types
_MEDIA_TYPE_MAP: dict[EmbyMediaType, MediaType] = {
    EmbyMediaType.MOVIE: MediaType.MOVIE,
    EmbyMediaType.EPISODE: MediaType.TVSHOW,
    EmbyMediaType.AUDIO: MediaType.MUSIC,
    EmbyMediaType.MUSIC_VIDEO: MediaType.VIDEO,
    EmbyMediaType.TRAILER: MediaType.VIDEO,
    EmbyMediaType.PHOTO: MediaType.IMAGE,
    EmbyMediaType.LIVE_TV: MediaType.CHANNEL,
}

_PLAYBACK_GENERAL_COMMANDS = frozenset({"SetVolume", "ToggleMute", "SetRepeatMode", "SetShuffle"})
_ANDROID_TV_GENERAL_COMMANDS = frozenset(
    {"DisplayContent", "Mute", "Unmute", "ToggleMute", "DisplayMessage", "PlayMediaSource"}
)
# Emby Playstate commands that do not map to the five transport flags below.
_OTHER_PLAYSTATE_COMMANDS = frozenset(
    {"FastForward", "PlayPause", "Rewind", "Seek", "SeekRelative"}
)


class _PagedFolder(Protocol):
    """Browse a page of a folder."""

    async def __call__(
        self, user_id: str, folder_id: str, /, *, start_index: int
    ) -> BrowseMedia: ...


class _PagedFilter(Protocol):
    """Browse a page of a folder scoped by a second route ID."""

    async def __call__(
        self, user_id: str, folder_id: str, filter_id: str, /, *, start_index: int
    ) -> BrowseMedia: ...


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EmbyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Emby media player from config entry.

    Args:
        hass: Home Assistant instance.
        entry: Config entry being set up.
        async_add_entities: Callback to add entities.
    """
    coordinator: EmbyDataUpdateCoordinator = entry.runtime_data.session_coordinator
    _LOGGER.debug("Setting up Emby media player platform")

    # Track which entities we've created
    known_devices: set[str] = set()

    @callback
    def async_add_new_entities() -> None:
        """Add entities for new sessions."""
        if coordinator.data is None:
            return

        new_entities: list[EmbyMediaPlayer] = []
        for device_id in coordinator.data:
            if device_id not in known_devices:
                _LOGGER.debug("Adding media player for device: %s", device_id)
                known_devices.add(device_id)
                new_entities.append(EmbyMediaPlayer(coordinator, device_id))

        if new_entities:
            async_add_entities(new_entities)

    # Add entities for existing sessions
    async_add_new_entities()

    # Discover new devices on coordinator updates.
    entry.async_on_unload(
        coordinator.async_add_listener(async_add_new_entities, SESSION_DISCOVERY_CONTEXT)
    )


class EmbyMediaPlayer(EmbyEntity, MediaPlayerEntity):
    """Representation of an Emby media player.

    This entity represents a single Emby client session that can
    play media. Full playback control is implemented in Phase 3.
    """

    _attr_name = None  # Use device name

    def __init__(
        self,
        coordinator: EmbyDataUpdateCoordinator,
        device_id: str,
    ) -> None:
        """Initialize the media player.

        Args:
            coordinator: The data update coordinator.
            device_id: The stable device identifier.
        """
        super().__init__(coordinator, device_id)
        # Cache for similar items to avoid repeated API calls
        self._similar_items_cache: list[dict[str, str]] | None = None
        self._similar_items_item_id: str | None = None

    @property
    def state(self) -> MediaPlayerState:
        """Return the state of the player.

        Returns:
            Current player state.
        """
        session = self.session
        if session is None:
            return MediaPlayerState.OFF

        if not session.is_playing:
            return MediaPlayerState.IDLE

        if session.play_state and session.play_state.is_paused:
            return MediaPlayerState.PAUSED

        return MediaPlayerState.PLAYING

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        """Return the supported features.

        Features are dynamically determined based on session capabilities.

        Returns:
            Bitmask of supported features.
        """
        session = self.session
        if session is None:
            return MediaPlayerEntityFeature(0)

        if not session.supports_remote_control:
            return MediaPlayerEntityFeature(0)

        commands = session.supported_commands
        features = (
            MediaPlayerEntityFeature.PLAY_MEDIA
            | MediaPlayerEntityFeature.BROWSE_MEDIA
            | MediaPlayerEntityFeature.MEDIA_ENQUEUE
            | MediaPlayerEntityFeature.SEARCH_MEDIA
        )

        # Transport controls: an empty SupportedCommands list means the client did
        # not report its command set, so all five stay advertised (issue #356).
        transport_gates = (
            ("Unpause", MediaPlayerEntityFeature.PLAY),
            ("Pause", MediaPlayerEntityFeature.PAUSE),
            ("Stop", MediaPlayerEntityFeature.STOP),
            ("NextTrack", MediaPlayerEntityFeature.NEXT_TRACK),
            ("PreviousTrack", MediaPlayerEntityFeature.PREVIOUS_TRACK),
        )
        # Emby Web (#568) and Emby Windows (#683) report general commands separately
        # from Playstate commands. Their shared playback signature is stronger than
        # a client name. Keep the narrower AndroidTv exception (#625), whose reported
        # general commands alone do not establish audio/video playback capability.
        # Any explicitly reported Playstate command takes precedence.
        known_general_profile = (
            {"Audio", "Video"}.issubset(session.playable_media_types)
            and _PLAYBACK_GENERAL_COMMANDS.issubset(commands)
        ) or (
            session.client_name == "AndroidTv" and _ANDROID_TV_GENERAL_COMMANDS.issubset(commands)
        )
        general_command_transport = (
            known_general_profile
            and not _OTHER_PLAYSTATE_COMMANDS.intersection(commands)
            and not any(command in commands for command, _ in transport_gates)
        )
        for command, flag in transport_gates:
            if not commands or general_command_transport or command in commands:
                features |= flag

        # Volume control if supported
        if "SetVolume" in commands:
            features |= MediaPlayerEntityFeature.VOLUME_SET
        # HA exposes both directions through one feature bit.
        if {"Mute", "Unmute"}.issubset(commands):
            features |= MediaPlayerEntityFeature.VOLUME_MUTE

        # Shuffle and repeat only when the client lists the command we send (issue #356)
        if "SetShuffleQueue" in commands:
            features |= MediaPlayerEntityFeature.SHUFFLE_SET
        if "SetRepeatMode" in commands:
            features |= MediaPlayerEntityFeature.REPEAT_SET

        # Seek if playback supports it
        if session.play_state and session.play_state.can_seek:
            features |= MediaPlayerEntityFeature.SEEK

        # CLEAR_PLAYLIST is intentionally never advertised: Emby has no verified
        # queue-clear command, and Stop does not clear the client queue (issue #356).

        return features

    @property
    def media_content_id(self) -> str | None:
        """Return the content ID of current playing media.

        Returns:
            Item ID or None if not playing.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None
        return session.now_playing.item_id

    @property
    def media_content_type(self) -> MediaType | str | None:
        """Return the content type of current playing media.

        Returns:
            HA MediaType or None if not playing.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None

        return _MEDIA_TYPE_MAP.get(session.now_playing.media_type, MediaType.VIDEO)

    @property
    def media_title(self) -> str | None:
        """Return the title of current playing media.

        Returns:
            Item name or None if not playing.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None
        return session.now_playing.name

    @property
    def media_series_title(self) -> str | None:
        """Return the series title for TV episodes.

        Returns:
            Series name or None if not an episode.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None
        return session.now_playing.series_name

    @property
    def media_season(self) -> str | None:
        """Return the season number.

        Returns:
            Season number as string or None.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None
        season = session.now_playing.season_number
        return str(season) if season is not None else None

    @property
    def media_episode(self) -> str | None:
        """Return the episode number.

        Returns:
            Episode number as string or None.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None
        episode = session.now_playing.episode_number
        return str(episode) if episode is not None else None

    @property
    def media_artist(self) -> str | None:
        """Return the artist of current playing media.

        Returns:
            Artist name(s) or None.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None

        artists = session.now_playing.artists
        if artists:
            return ", ".join(artists)
        return session.now_playing.album_artist

    @property
    def media_album_name(self) -> str | None:
        """Return the album of current playing media.

        Returns:
            Album name or None.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None
        return session.now_playing.album

    @property
    def media_album_artist(self) -> str | None:
        """Return the album artist of current playing media.

        Returns:
            Album artist or None.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None
        return session.now_playing.album_artist

    @property
    def media_image_url(self) -> str | None:
        """Return the image URL of current playing media.

        Implements fallback hierarchy:
        1. Item's Primary image (if available)
        2. Series Primary image (for episodes without images)
        3. Album Primary image (for audio without images)
        4. Item Primary image without tag (fallback)

        Returns:
            Full URL to the image or None if not playing.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None

        now_playing = session.now_playing
        image_tags_dict = dict(now_playing.image_tags)

        # Check if item has a Primary image tag
        primary_tag = image_tags_dict.get("Primary")

        # Get the client for image URL generation
        # Type cast needed due to CoordinatorEntity generic type erasure
        coordinator: EmbyDataUpdateCoordinator = self.coordinator

        if primary_tag:
            # Item has its own Primary image
            return coordinator.get_image_url(
                now_playing.item_id,
                image_type="Primary",
                tag=primary_tag,
            )

        # Fallback: Episode -> Series
        if now_playing.series_id:
            return coordinator.get_image_url(
                now_playing.series_id,
                image_type="Primary",
                tag=None,
            )

        # Fallback: Audio -> Album
        if now_playing.album_id:
            return coordinator.get_image_url(
                now_playing.album_id,
                image_type="Primary",
                tag=None,
            )

        # Final fallback: Use item ID without tag
        return coordinator.get_image_url(
            now_playing.item_id,
            image_type="Primary",
            tag=None,
        )

    @property
    def media_duration(self) -> int | None:
        """Return the duration of current playing media in seconds.

        Returns:
            Duration in seconds or None.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None
        duration = session.now_playing.duration_seconds
        return int(duration) if duration is not None else None

    @property
    def media_position(self) -> int | None:
        """Return the current position in seconds.

        Returns:
            Position in seconds or None.
        """
        session = self.session
        if session is None or session.play_state is None:
            return None
        return int(session.play_state.position_seconds)

    @property
    def media_position_updated_at(self) -> datetime | None:
        """Return when position was last updated.

        Returns:
            Timestamp or None.
        """
        session = self.session
        if session is None or session.play_state is None:
            return None
        result: datetime = self.coordinator.position_updated_at(
            self._device_id,
            session.play_state.position_seconds,
        )
        return result

    @property
    def volume_level(self) -> float | None:
        """Return the volume level (0.0 to 1.0).

        Returns:
            Volume level or None.
        """
        session = self.session
        if session is None or session.play_state is None:
            return None
        return session.play_state.volume_level

    @property
    def is_volume_muted(self) -> bool | None:
        """Return True if volume is muted.

        Returns:
            True if muted, False if not, None if unknown.
        """
        session = self.session
        if session is None or session.play_state is None:
            return None
        return session.play_state.is_muted

    @property
    def media_type_raw(self) -> str | None:
        """Return the raw Emby media type (e.g. "Movie", "Audio").

        Returns:
            Raw type string or None if not playing.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None
        return session.now_playing.media_type_raw

    @property
    def video_codec(self) -> str | None:
        """Return the video codec from the currently playing item.

        Returns:
            Codec string or None if not playing or no video stream.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None
        return session.now_playing.video_codec

    @property
    def video_display_title(self) -> str | None:
        """Return the video display title from the currently playing item.

        Returns:
            Display title string or None if not playing or no video stream.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None
        return session.now_playing.video_display_title

    @property
    def audio_codec(self) -> str | None:
        """Return the audio codec from the currently playing item.

        Returns:
            Codec string or None if not playing or no audio stream.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None
        return session.now_playing.audio_codec

    @property
    def audio_channel_layout(self) -> str | None:
        """Return the audio channel layout from the currently playing item.

        Returns:
            Channel layout string or None if not playing or no audio stream.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None
        return session.now_playing.audio_channel_layout

    @property
    def audio_display_title(self) -> str | None:
        """Return the audio display title from the currently playing item.

        Returns:
            Display title string or None if not playing or no audio stream.
        """
        session = self.session
        if session is None or session.now_playing is None:
            return None
        return session.now_playing.audio_display_title

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Return entity specific state attributes.

        Returns:
            Dictionary of extra attributes including queue and similar items.
        """
        session = self.session
        if session is None:
            return {}

        attrs: dict[str, object] = {}

        # Media stream details (only when present, so idle state stays clean)
        stream_attrs: dict[str, str | None] = {
            "media_type_raw": self.media_type_raw,
            "video_codec": self.video_codec,
            "video_display_title": self.video_display_title,
            "audio_codec": self.audio_codec,
            "audio_channel_layout": self.audio_channel_layout,
            "audio_display_title": self.audio_display_title,
        }
        attrs.update({key: value for key, value in stream_attrs.items() if value is not None})

        # Queue information
        if session.queue_item_ids:
            attrs["queue_size"] = len(session.queue_item_ids)
            if session.queue_position is not None:
                attrs["queue_position"] = session.queue_position + 1  # 1-based for display

        # Similar items (if cached and for current item)
        if (
            self._similar_items_cache is not None
            and session.now_playing is not None
            and self._similar_items_item_id == session.now_playing.item_id
        ):
            attrs["similar_items"] = self._similar_items_cache

        return attrs

    async def async_update_similar_items(self) -> None:
        """Fetch and cache similar items for the currently playing media.

        This method should be called when the now playing item changes
        to refresh the similar items cache.
        """
        session = self.session
        if session is None or session.now_playing is None:
            self._similar_items_cache = None
            self._similar_items_item_id = None
            return

        current_item_id = session.now_playing.item_id

        # Skip if already cached for this item
        if self._similar_items_item_id == current_item_id:
            return

        # Fetch similar items from API (configured user only, issue #340)
        user_id = get_configured_user_id(self.coordinator.config_entry)
        if user_id is None:
            self._similar_items_cache = None
            self._similar_items_item_id = None
            return

        try:
            await self._async_ensure_user_exists(user_id)
        except BrowseError as err:
            _LOGGER.warning("Similar items unavailable: %s", err)
            self._similar_items_cache = None
            self._similar_items_item_id = None
            return

        try:
            similar_items = await self.coordinator.client.async_get_similar_items(
                user_id=user_id,
                item_id=current_item_id,
                limit=10,  # Limit to 10 similar items for the attribute
            )
            # Transform to simpler format for attribute
            self._similar_items_cache = [
                {
                    "id": item.get("Id", ""),
                    "name": item.get("Name", ""),
                    "type": item.get("Type", ""),
                }
                for item in similar_items
            ]
            self._similar_items_item_id = current_item_id
        except EmbyError:
            _LOGGER.debug("Failed to fetch similar items for %s", current_item_id)
            self._similar_items_cache = None
            self._similar_items_item_id = None

    async def async_set_volume_level(self, volume: float) -> None:
        """Set volume level (0.0 to 1.0).

        Args:
            volume: Volume level between 0.0 and 1.0.
        """
        session = self.session
        if session is None:
            return

        # Convert to 0-100 range for Emby
        volume_percent = int(volume * 100)
        await self.coordinator.client.async_send_command(
            session.session_id,
            "SetVolume",
            # GeneralCommand.Arguments is Dictionary<string,string> (SDK).
            {"Volume": str(volume_percent)},
        )

    async def async_mute_volume(self, mute: bool) -> None:
        """Mute or unmute the volume.

        Args:
            mute: True to mute, False to unmute.
        """
        session = self.session
        if session is None:
            return

        command = "Mute" if mute else "Unmute"
        await self.coordinator.client.async_send_command(
            session.session_id,
            command,
        )

    async def async_media_play(self) -> None:
        """Send play command."""
        session = self.session
        if session is None:
            return

        await self.coordinator.client.async_send_playback_command(
            session.session_id,
            "Unpause",
        )

    async def async_media_pause(self) -> None:
        """Send pause command."""
        session = self.session
        if session is None:
            return

        await self.coordinator.client.async_send_playback_command(
            session.session_id,
            "Pause",
        )

    async def async_media_stop(self) -> None:
        """Send stop command."""
        session = self.session
        if session is None:
            return

        await self.coordinator.client.async_send_playback_command(
            session.session_id,
            "Stop",
        )

    async def async_clear_playlist(self) -> None:
        """Clear the playback queue. Not supported.

        Emby has no verified queue-clear command. Stop does not establish
        that the client removed its queue, so it is never sent as a clear
        and the queue is left untouched (issue #356).

        Raises:
            HomeAssistantError: Always, because clearing the queue is unsupported.
        """
        raise HomeAssistantError(
            "Clearing the queue is not supported by this Emby client; "
            "use stop to end playback instead"
        )

    @property
    def shuffle(self) -> bool | None:
        """Return the shuffle state reported by the session, or None if unknown."""
        session = self.session
        if session is None or session.play_state is None:
            return None
        return session.play_state.shuffle

    @property
    def repeat(self) -> RepeatMode | None:
        """Return the repeat mode reported by the session, or None if unknown."""
        session = self.session
        if session is None or session.play_state is None:
            return None
        emby_to_ha: dict[str, RepeatMode] = {
            "RepeatNone": RepeatMode.OFF,
            "RepeatOne": RepeatMode.ONE,
            "RepeatAll": RepeatMode.ALL,
        }
        repeat_mode = session.play_state.repeat_mode
        if repeat_mode is None:
            return None
        return emby_to_ha.get(repeat_mode)

    async def async_media_next_track(self) -> None:
        """Send next track command."""
        session = self.session
        if session is None:
            return

        await self.coordinator.client.async_send_playback_command(
            session.session_id,
            "NextTrack",
        )

    async def async_media_previous_track(self) -> None:
        """Send previous track command."""
        session = self.session
        if session is None:
            return

        await self.coordinator.client.async_send_playback_command(
            session.session_id,
            "PreviousTrack",
        )

    async def async_media_seek(self, position: float) -> None:
        """Seek to position in seconds.

        Args:
            position: Position in seconds to seek to.
        """
        session = self.session
        if session is None:
            return

        from .api import seconds_to_ticks

        position_ticks = seconds_to_ticks(position)
        await self.coordinator.client.async_send_seek(
            session.session_id,
            position_ticks,
        )

    async def async_set_shuffle(self, shuffle: bool) -> None:
        """Set shuffle mode.

        Args:
            shuffle: Whether to enable shuffle mode.
        """
        session = self.session
        if session is None:
            return

        mode = "Shuffle" if shuffle else "Sorted"
        await self.coordinator.client.async_send_general_command(
            session.session_id,
            "SetShuffleQueue",
            {"ShuffleMode": mode},
        )

    async def async_set_repeat(self, repeat: RepeatMode) -> None:
        """Set repeat mode.

        Args:
            repeat: The repeat mode to set.
        """
        session = self.session
        if session is None:
            return

        # Map Home Assistant repeat modes to Emby repeat modes
        emby_modes: dict[RepeatMode, str] = {
            RepeatMode.OFF: "RepeatNone",
            RepeatMode.ONE: "RepeatOne",
            RepeatMode.ALL: "RepeatAll",
        }
        mode = emby_modes.get(repeat, "RepeatNone")
        await self.coordinator.client.async_send_general_command(
            session.session_id,
            "SetRepeatMode",
            {"RepeatMode": mode},
        )

    async def async_play_media(
        self,
        media_type: MediaType | str,
        media_id: str,
        enqueue: MediaPlayerEnqueue | None = None,
        **kwargs: object,
    ) -> None:
        """Play media on this player.

        Args:
            media_type: Type of media to play.
            media_id: Emby item ID, browse route, Media Source URI, or explicit series resume.
            enqueue: Enqueue behavior (play, add, next, replace).
            **kwargs: Additional arguments (unused).
        """
        session = self.session
        if session is None:
            return

        content_type, ids = self._parse_play_media_id(media_id)

        if content_type == "resume_series":
            if enqueue in (MediaPlayerEnqueue.ADD, MediaPlayerEnqueue.NEXT):
                raise HomeAssistantError("Emby series resume does not support enqueue add or next")
            await self._async_resume_series(ids[0], session.session_id)
            return

        # Determine the play command based on enqueue option
        play_command = "PlayNow"
        if enqueue == MediaPlayerEnqueue.ADD:
            play_command = "PlayLast"
        elif enqueue == MediaPlayerEnqueue.NEXT:
            play_command = "PlayNext"
        # PLAY and REPLACE both use PlayNow

        # A literal, validated ID needs no library lookup on legacy API-key-only
        # entries. Encoded selectors and entries with a profile remain scoped.
        if ":" not in media_id and get_configured_user_id(self.coordinator.config_entry) is None:
            item_ids = ids
        else:
            item_ids = await self._resolve_play_media_ids(content_type, ids)
        if not item_ids:
            raise HomeAssistantError("Emby selection has no playable items")
        if any(not _PLAY_ITEM_ID.fullmatch(item_id) for item_id in item_ids):
            raise HomeAssistantError("Emby selection contains an invalid item ID")

        await self.coordinator.client.async_play_items(
            session.session_id,
            item_ids,
            start_position_ticks=0,
            play_command=play_command,
        )

    def _parse_play_media_id(self, media_id: str) -> tuple[str, list[str]]:
        """Translate a local selector without resolving it to a stream URL."""
        if media_id.startswith(URI_SCHEME):
            domain, _, identifier = media_id.removeprefix(URI_SCHEME).partition("/")
            if domain != DOMAIN:
                raise HomeAssistantError("Only Emby Media Source selections are playable")
            server_id, source_type, item_id = parse_identifier(identifier)
            if server_id != self.coordinator.server_id:
                raise HomeAssistantError("Media Source selection is not from this Emby server")
            if source_type in {"album", "musicalbum", "playlist"}:
                content_type = "album" if source_type == "musicalbum" else source_type
            elif source_type is not None and (
                source_type == "track" or can_play_emby_type(source_type)
            ):
                content_type = "item"
            else:
                raise HomeAssistantError("Media Source selection is not playable on Emby")
            ids = [item_id or ""]
        else:
            route, ids = decode_content_id(media_id)
            if route == PLAYER_PAGE_ROUTE:
                raise HomeAssistantError("Browse pages are not playable")
            if route in VIRTUAL_FOLDERS or route in FLAT_LIBRARY_FOLDERS:
                raise HomeAssistantError("Browse folders are not playable")
            content_type = route
            if not ids:  # A bare native ID has no encoded route arguments.
                content_type, ids = "item", [media_id]

        if len(ids) != _PLAY_ROUTE_ID_COUNTS.get(content_type) or any(
            not _PLAY_ITEM_ID.fullmatch(item_id) for item_id in ids
        ):
            raise HomeAssistantError("Invalid Emby media ID")
        return content_type, ids

    async def _resolve_play_media_ids(self, content_type: str, ids: list[str]) -> list[str]:
        """Resolve content type and IDs to playable item IDs.

        Handles containers like albums, seasons, and playlists by fetching
        all child items and returning their IDs for queue playback.

        Args:
            content_type: The content type (item, album, season, playlist).
            ids: List of IDs from the decoded content ID.

        Returns:
            List of playable item IDs.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        user_id = await async_require_browse_profile(coordinator, self.hass)
        self._require_current_play_profile(user_id)
        client = coordinator.client

        if content_type == "album" and len(ids) == 1:
            # Get all tracks from the album
            items = await client.async_get_album_tracks(user_id, ids[0])
        elif content_type == "season" and len(ids) == 2:
            # Get all episodes from the season
            items = await client.async_get_episodes(user_id, ids[0], ids[1])
        elif content_type == "playlist" and len(ids) == 1:
            # Get all items from the playlist
            items = await client.async_get_playlist_items(user_id, ids[0])
        else:
            return ids[:1]

        self._require_current_play_profile(user_id)
        return [item["Id"] for item in items]

    def _require_current_play_profile(self, user_id: str) -> None:
        """Do not dispatch with a profile changed during verification or expansion."""
        if get_configured_user_id(self.coordinator.config_entry) != user_id:
            raise HomeAssistantError(
                "The configured Emby profile changed during playback selection"
            )

    async def _async_resume_series(self, series_id: str, session_id: str) -> None:
        """Play one scoped Next Up or unmistakably in-progress episode."""
        coordinator = self.coordinator
        user_id = await async_require_browse_profile(coordinator, self.hass)
        self._require_current_play_profile(user_id)
        client = coordinator.client
        try:
            next_up = await client.async_get_series_next_up(user_id, series_id)
            self._require_current_play_profile(user_id)
            if next_up:
                item_id, ticks, played = _series_episode_progress(next_up[0], series_id)
                candidates = [] if played else [(item_id, ticks)]
            else:
                # Next Up can be empty before the profile completes its first episode.
                episodes = await client.async_get_episodes(
                    user_id, series_id, enable_user_data=True
                )
                self._require_current_play_profile(user_id)
                candidates = []
                for episode in episodes:
                    item_id, ticks, played = _series_episode_progress(episode, series_id)
                    if not played and ticks > 0:
                        candidates.append((item_id, ticks))
        except EmbyError as err:
            raise HomeAssistantError("Could not read Emby series progress") from err

        if not candidates:
            raise HomeAssistantError("Emby found no episode to resume for this series and profile")
        if len(candidates) > 1:
            raise HomeAssistantError(
                "Emby found multiple in-progress episodes; choose an episode directly"
            )
        current_session = self.session
        if current_session is None or current_session.session_id != session_id:
            raise HomeAssistantError("The Emby player session changed during series resume")
        item_id, ticks = candidates[0]
        await client.async_play_items(
            session_id, [item_id], start_position_ticks=ticks, play_command="PlayNow"
        )

    async def async_search_media(
        self,
        query: SearchMediaQuery,
    ) -> SearchMedia:
        """Search for media in Emby library.

        Supports voice assistant commands like "Play X-Files Season 1 Episode 12".

        Args:
            query: Search query containing search string and optional filters.

        Returns:
            SearchMedia with list of matching BrowseMedia results.
        """
        if not query.search_query.strip():
            return SearchMedia(result=[])

        # Issue #453: the same type mapping media-source search uses (one table).
        allowed_types = emby_types_for_search(query)
        if allowed_types is not None and not allowed_types:
            # Contradictory filters (for example music with a movie class) match nothing.
            return SearchMedia(result=[])

        user_id = get_configured_user_id(self.coordinator.config_entry)
        if user_id is None:
            return SearchMedia(result=[])
        await self._async_ensure_user_exists(user_id)

        include_item_types = ",".join(sorted(allowed_types)) if allowed_types is not None else None

        # Perform search
        items = await self.coordinator.client.async_search_items(
            user_id=user_id,
            search_term=query.search_query,
            include_item_types=include_item_types,
        )

        # Issue #453: never return a type the caller excluded, even if Emby did.
        if allowed_types is not None:
            items = [found for found in items if found["Type"] in allowed_types]

        # Convert results to BrowseMedia
        results: list[BrowseMedia] = []
        for item in items:
            results.append(self._item_to_browse_media(item))

        return SearchMedia(result=results)

    async def _async_ensure_user_exists(self, user_id: str) -> None:
        """Raise BrowseError if the configured user no longer exists (issue #340).

        Used outside browse so a deleted configured user fails closed before any
        upstream item call.

        Args:
            user_id: The configured Emby user ID.

        Raises:
            BrowseError: If the user is not on the server or cannot be verified.
        """
        try:
            users = await self.coordinator.client.async_get_users()
        except EmbyError as err:
            raise BrowseError(f"Could not verify configured Emby user {user_id}: {err}") from err
        if not any(str(user.get("Id", "")) == user_id for user in users):
            raise BrowseError(
                f"Configured Emby user {user_id} no longer exists. "
                "Remove and re-add the Emby integration entry, choosing an existing user during setup."
            )

    async def async_browse_media(
        self,
        media_content_type: MediaType | str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        """Implement the media browsing interface.

        Args:
            media_content_type: Type of content to browse.
            media_content_id: ID of content to browse (encoded as type:id).

        Returns:
            BrowseMedia object with browsable content.

        Raises:
            BrowseError: If the configured profile is absent, disabled or unverifiable,
                the folder is invalid, or the upstream request fails.
        """
        user_id = await async_require_browse_profile(self.coordinator, self.hass)
        try:
            return await self._async_browse_node(user_id, media_content_id)
        except EmbyError as err:
            raise await async_browse_error(self.hass, "browse_request_failed") from err

    async def _async_browse_node(self, user_id: str, media_content_id: str | None) -> BrowseMedia:
        """Dispatch a browse request with its verified profile."""
        # Root level - show libraries
        if media_content_id is None:
            return await self._async_browse_root(user_id)

        # Parse the content ID to determine what to browse
        route = media_content_id
        start_index = 0
        is_page = route.partition(":")[0] == PLAYER_PAGE_ROUTE
        if is_page:
            _, _, payload = route.partition(":")
            offset, _, route = payload.partition(":")
            try:
                start_index = parse_browse_offset(offset)
            except ValueError as err:
                raise await async_browse_error(self.hass, "browse_unknown_folder") from err
        content_type, ids = decode_content_id(route)
        # Older Live TV identifiers used a trailing delimiter with no ID.
        if not is_page and content_type == "livetv" and ids in ([], [""]):
            return await self._async_browse_livetv(user_id)
        if any(not value.strip() for value in ids):
            raise await async_browse_error(self.hass, "browse_unknown_folder")

        folder_routes: dict[str, _PagedFolder] = {
            "library": self._async_browse_library,
            "album": self._async_browse_album,
            "playlist": self._async_browse_playlist,
            "collection": self._async_browse_collection,
            "musicplaylists": self._async_browse_music_playlists,
            "moviecollection": self._async_browse_movie_collections,
            "moviepeople": self._async_browse_movie_people,
        }
        filter_routes: dict[str, _PagedFilter] = {
            "season": self._async_browse_season,
            "musicartistletter": self._async_browse_artists_by_letter,
            "musicalbumletter": self._async_browse_albums_by_letter,
            "musicgenre": self._async_browse_genre_items,
            "movieazletter": self._async_browse_movies_by_letter,
            "tvazletter": self._async_browse_tv_by_letter,
            "movieyearitems": self._async_browse_movies_by_year,
            "tvyearitems": self._async_browse_tv_by_year,
            "moviedecadeitems": self._async_browse_movies_by_decade,
            "tvdecadeitems": self._async_browse_tv_by_decade,
            "moviegenreitems": self._async_browse_movies_by_genre,
            "tvgenreitems": self._async_browse_tv_by_genre,
            "moviestudioitems": self._async_browse_movies_by_studio,
            "tvstudioitems": self._async_browse_tv_by_studio,
            "person": self._async_browse_person,
            "movietag": self._async_browse_movies_by_tag,
        }
        if content_type in VIRTUAL_FOLDERS:
            if ids:
                raise await async_browse_error(self.hass, "browse_unknown_folder")
            page = await self._async_browse_virtual_folder(user_id, content_type, start_index)
        elif content_type in FLAT_LIBRARY_FOLDERS:
            if len(ids) != 1:
                raise await async_browse_error(self.hass, "browse_unknown_folder")
            page = await self._async_browse_flat_library(user_id, content_type, ids[0], start_index)
        elif browse_folder := folder_routes.get(content_type):
            if len(ids) != 1:
                raise await async_browse_error(self.hass, "browse_unknown_folder")
            page = await browse_folder(user_id, ids[0], start_index=start_index)
        elif browse_filter := filter_routes.get(content_type):
            if len(ids) != 2 or (
                content_type in {"moviedecadeitems", "tvdecadeitems"}
                and not is_browse_decade(ids[1])
            ):
                raise await async_browse_error(self.hass, "browse_unknown_folder")
            page = await browse_filter(user_id, ids[0], ids[1], start_index=start_index)
        else:
            if is_page:
                raise await async_browse_error(self.hass, "browse_unknown_folder")
            return await self._async_browse_menu(user_id, content_type, ids)
        page.media_content_id = media_content_id
        if is_page:
            page.can_play = False
        return page

    async def _async_browse_menu(
        self, user_id: str, content_type: str, ids: list[str]
    ) -> BrowseMedia:
        """Dispatch an unpaged browse route."""
        if content_type == "musiclibrary" and len(ids) == 1:
            return await self._async_browse_music_library(user_id, ids[0])

        if content_type == "musicartists" and len(ids) == 1:
            return await self._async_browse_music_artists(user_id, ids[0])

        if content_type == "musicalbums" and len(ids) == 1:
            return await self._async_browse_music_albums(user_id, ids[0])

        if content_type == "musicgenres" and len(ids) == 1:
            return await self._async_browse_music_genres(user_id, ids[0])

        if content_type == "series" and len(ids) == 1:
            return await self._async_browse_series(user_id, ids[0])

        if content_type == "artist" and len(ids) == 1:
            return await self._async_browse_artist(user_id, ids[0])

        # Movie library routing
        if content_type == "movielibrary" and len(ids) == 1:
            return await self._async_browse_movie_library(user_id, ids[0])
        if content_type == "movieaz" and len(ids) == 1:
            return await self._async_browse_movie_az(user_id, ids[0])
        if content_type == "movieyear" and len(ids) == 1:
            return await self._async_browse_movie_years(user_id, ids[0])
        if content_type == "moviedecade" and len(ids) == 1:
            return await self._async_browse_movie_decades(user_id, ids[0])
        if content_type == "moviegenre" and len(ids) == 1:
            return await self._async_browse_movie_genres(user_id, ids[0])
        if content_type == "moviestudio" and len(ids) == 1:
            return await self._async_browse_movie_studios(user_id, ids[0])
        if content_type == "movietags" and len(ids) == 1:
            return await self._async_browse_movie_tags(user_id, ids[0])

        # TV library routing
        if content_type == "tvlibrary" and len(ids) == 1:
            return await self._async_browse_tv_library(user_id, ids[0])
        if content_type == "tvaz" and len(ids) == 1:
            return await self._async_browse_tv_az(user_id, ids[0])
        if content_type == "tvyear" and len(ids) == 1:
            return await self._async_browse_tv_years(user_id, ids[0])
        if content_type == "tvdecade" and len(ids) == 1:
            return await self._async_browse_tv_decades(user_id, ids[0])
        if content_type == "tvgenre" and len(ids) == 1:
            return await self._async_browse_tv_genres(user_id, ids[0])
        if content_type == "tvstudio" and len(ids) == 1:
            return await self._async_browse_tv_studios(user_id, ids[0])

        # Default: try to browse as a library
        raise await async_browse_error(self.hass, "browse_unknown_folder")

    async def _async_page_nodes(
        self, base_id: str, media_type: str, start_index: int, has_more: bool
    ) -> list[BrowseMedia]:
        """Keep page links distinct from legacy and playable content IDs."""
        return [
            BrowseMedia(
                media_class=MediaClass.DIRECTORY,
                media_content_id=encode_content_id(PLAYER_PAGE_ROUTE, str(offset), base_id),
                media_content_type=media_type,
                title=title,
                can_play=False,
                can_expand=True,
            )
            for offset, title in await async_page_links(self.hass, start_index, has_more)
        ]

    async def _async_browse_root(self, user_id: str) -> BrowseMedia:
        """Browse root level - show user libraries.

        Args:
            user_id: The user ID for API calls.

        Returns:
            BrowseMedia with libraries as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        libraries = await client.async_get_user_views(user_id)

        children: list[BrowseMedia] = []
        for library in libraries:
            children.append(self._library_to_browse_media(library))

        children.extend(
            BrowseMedia(
                media_class=MediaClass.DIRECTORY,
                media_content_id=kind,
                media_content_type=MediaType.VIDEO,
                title=title,
                can_play=False,
                can_expand=True,
            )
            for kind, title in (await async_virtual_folder_titles(self.hass)).items()
        )
        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id="",
            media_content_type=MediaType.VIDEO,
            title="Emby",
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_virtual_folder(
        self, user_id: str, kind: str, start_index: int
    ) -> BrowseMedia:
        """Return regular item IDs and native navigation for a profile folder."""
        result = await async_virtual_folder_page(self.coordinator, user_id, kind, start_index)
        items = result["Items"]
        children = [self._item_to_browse_media(item) for item in items]
        children.extend(
            await self._async_page_nodes(
                kind,
                MediaType.VIDEO,
                start_index,
                has_next_page(items, result.get("TotalRecordCount"), start_index),
            )
        )
        title = (await async_virtual_folder_titles(self.hass))[kind]
        require_current_browse_profile(self.coordinator, user_id)
        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=kind,
            media_content_type=MediaType.VIDEO,
            title=title,
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_flat_library(
        self, user_id: str, kind: str, library_id: str, start_index: int
    ) -> BrowseMedia:
        """Render ordinary item tiles and retain the library in page links."""
        result = await async_flat_library_page(
            self.coordinator, user_id, kind, library_id, start_index
        )
        items = result["Items"]
        children = [self._item_to_browse_media(item) for item in items]
        base_id = encode_content_id(kind, library_id)
        media_type = MediaType.VIDEO
        children.extend(
            await self._async_page_nodes(
                base_id,
                media_type,
                start_index,
                has_next_page(items, result.get("TotalRecordCount"), start_index),
            )
        )
        title = await async_flat_library_title(self.hass, kind)
        require_current_browse_profile(self.coordinator, user_id)
        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=media_type,
            title=title,
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_library(
        self, user_id: str, library_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse a library's contents.

        Args:
            user_id: The user ID for API calls.
            library_id: The library/folder ID.

        Returns:
            BrowseMedia with library items as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        result = await client.async_get_items(
            user_id, parent_id=library_id, limit=BROWSE_PAGE_SIZE, start_index=start_index
        )
        items = result.get("Items", [])

        children: list[BrowseMedia] = []
        for item in items:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("library", library_id)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.VIDEO,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.VIDEO,
            title=await async_browse_title(self.hass, "library"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_music_library(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse a music library - show category menu.

        Music libraries show categories (Artists, Albums, Genres, Playlists)
        to organize large collections effectively.

        Args:
            user_id: The user ID for API calls.
            library_id: The music library ID.

        Returns:
            BrowseMedia with categories as children.
        """
        labels = await async_browse_labels(self.hass)
        categories = [
            (labels["artists"], "musicartists", MediaClass.DIRECTORY),
            (labels["albums"], "musicalbums", MediaClass.DIRECTORY),
            (labels["genres"], "musicgenres", MediaClass.DIRECTORY),
            (labels["playlists"], "musicplaylists", MediaClass.PLAYLIST),
        ]

        children: list[BrowseMedia] = []
        for title, content_type, media_class in categories:
            children.append(
                BrowseMedia(
                    media_class=media_class,
                    media_content_id=encode_content_id(content_type, library_id),
                    media_content_type=MediaType.MUSIC,
                    title=title,
                    can_play=False,
                    can_expand=True,
                    thumbnail=None,
                )
            )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("musiclibrary", library_id),
            media_content_type=MediaType.MUSIC,
            title=labels["music_library"],
            can_play=False,
            can_expand=True,
            children=children,
        )

    def _build_letter_menu(
        self,
        content_type: str,
        library_id: str,
        media_content_type: MediaType = MediaType.MUSIC,
    ) -> list[BrowseMedia]:
        """Build A-Z letter menu for large library navigation.

        Args:
            content_type: The content type prefix (e.g., 'musicartistletter').
            library_id: The library ID.
            media_content_type: The media content type (MUSIC, VIDEO, TVSHOW).

        Returns:
            List of BrowseMedia items for # and A-Z letters.
        """
        letters = ["#"] + [chr(i) for i in range(ord("A"), ord("Z") + 1)]
        children: list[BrowseMedia] = []

        for letter in letters:
            children.append(
                BrowseMedia(
                    media_class=MediaClass.DIRECTORY,
                    media_content_id=encode_content_id(content_type, library_id, letter),
                    media_content_type=media_content_type,
                    title=letter,
                    can_play=False,
                    can_expand=True,
                    thumbnail=None,
                )
            )

        return children

    def _build_decade_menu(
        self,
        content_type: str,
        library_id: str,
        media_content_type: MediaType = MediaType.VIDEO,
    ) -> list[BrowseMedia]:
        """Build decade menu for library navigation.

        Args:
            content_type: The content type prefix (e.g., 'moviedecadeitems').
            library_id: The library ID.
            media_content_type: The media content type (VIDEO, TVSHOW).

        Returns:
            List of BrowseMedia items for decades from 2020s to 1920s.
        """
        # Decades from 2020s down to 1920s
        decades = list(range(2020, 1910, -10))
        children: list[BrowseMedia] = []

        for decade in decades:
            children.append(
                BrowseMedia(
                    media_class=MediaClass.DIRECTORY,
                    media_content_id=encode_content_id(content_type, library_id, str(decade)),
                    media_content_type=media_content_type,
                    title=f"{decade}s",
                    can_play=False,
                    can_expand=True,
                    thumbnail=None,
                )
            )

        return children

    async def _async_browse_music_artists(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse music artists category - show A-Z letter menu.

        Args:
            user_id: The user ID for API calls.
            library_id: The music library ID.

        Returns:
            BrowseMedia with A-Z letters as children.
        """
        children = self._build_letter_menu("musicartistletter", library_id)

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("musicartists", library_id),
            media_content_type=MediaType.MUSIC,
            title=await async_browse_title(self.hass, "artists"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_items_by_letter(
        self,
        user_id: str,
        library_id: str,
        letter: str,
        item_type: str,
        content_id_type: str,
        media_content_type: str,
        partition_title_key: str,
        item_converter: Callable[[EmbyBrowseItem], BrowseMedia] | None = None,
        *,
        start_index: int = 0,
    ) -> BrowseMedia:
        """Browse items starting with a specific letter.

        Generic helper for letter-based browsing across different item types.
        This reduces code duplication between artists, albums, movies, and TV shows.

        Args:
            user_id: The user ID for API calls.
            library_id: The library ID to browse.
            letter: The letter to filter by (# for numbers/symbols).
            item_type: The Emby item type (e.g., "Movie", "Series", "MusicArtist").
            content_id_type: The content ID type for encoding (e.g., "movieazletter").
            media_content_type: The HA media content type (e.g., MediaType.VIDEO).
            partition_title_key: Translation key for the contextual partition title.
            item_converter: Optional function to convert items to BrowseMedia.
                            Defaults to _item_to_browse_media.

        Returns:
            BrowseMedia with filtered items as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        result = await client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types=item_type,
            recursive=True,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
            **letter_filter(letter),
        )
        if item_type in ("MusicArtist", "MusicAlbum"):
            validate_browse_items(result)
        items = result.get("Items", [])

        # Use provided converter or default to _item_to_browse_media
        converter = item_converter if item_converter else self._item_to_browse_media
        children: list[BrowseMedia] = [converter(item) for item in items]

        base_id = encode_content_id(content_id_type, library_id, letter)
        children.extend(
            await self._async_page_nodes(
                base_id,
                media_content_type,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=media_content_type,
            title=await async_browse_title(self.hass, partition_title_key, partition=letter),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_artists_by_letter(
        self, user_id: str, library_id: str, letter: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse artists starting with a specific letter.

        Args:
            user_id: The user ID for API calls.
            library_id: The music library ID.
            letter: The letter to filter by (# for numbers/symbols).

        Returns:
            BrowseMedia with filtered artists as children.
        """
        return await self._async_browse_items_by_letter(
            user_id=user_id,
            library_id=library_id,
            letter=letter,
            item_type="MusicArtist",
            content_id_type="musicartistletter",
            media_content_type=MediaType.MUSIC,
            partition_title_key="artists_partition",
            start_index=start_index,
        )

    async def _async_browse_music_albums(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse music albums category - show A-Z letter menu.

        Args:
            user_id: The user ID for API calls.
            library_id: The music library ID.

        Returns:
            BrowseMedia with A-Z letters as children.
        """
        children = self._build_letter_menu("musicalbumletter", library_id)

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("musicalbums", library_id),
            media_content_type=MediaType.MUSIC,
            title=await async_browse_title(self.hass, "albums"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_albums_by_letter(
        self, user_id: str, library_id: str, letter: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse albums starting with a specific letter.

        Args:
            user_id: The user ID for API calls.
            library_id: The music library ID.
            letter: The letter to filter by.

        Returns:
            BrowseMedia with filtered albums as children.
        """
        return await self._async_browse_items_by_letter(
            user_id=user_id,
            library_id=library_id,
            letter=letter,
            item_type="MusicAlbum",
            content_id_type="musicalbumletter",
            media_content_type=MediaType.MUSIC,
            partition_title_key="albums_partition",
            item_converter=self._album_to_browse_media,
            start_index=start_index,
        )

    async def _async_browse_music_genres(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse music genres.

        Args:
            user_id: The user ID for API calls.
            library_id: The music library ID.

        Returns:
            BrowseMedia with genres as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        genres = await client.async_get_music_genres(user_id, library_id)

        children: list[BrowseMedia] = []
        for genre in genres:
            children.append(
                BrowseMedia(
                    media_class=MediaClass.GENRE,
                    media_content_id=encode_content_id("musicgenre", library_id, genre["Id"]),
                    media_content_type=MediaType.MUSIC,
                    title=genre["Name"],
                    can_play=False,
                    can_expand=True,
                    thumbnail=None,
                )
            )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("musicgenres", library_id),
            media_content_type=MediaType.MUSIC,
            title=await async_browse_title(self.hass, "genres"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_genre_items(
        self, user_id: str, library_id: str, genre_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse items in a genre.

        Args:
            user_id: The user ID for API calls.
            library_id: The music library ID.
            genre_id: The genre ID.

        Returns:
            BrowseMedia with albums in the genre as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        # Fetch albums in this genre using genre_ids filter
        result = await client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="MusicAlbum",
            recursive=True,
            genre_ids=genre_id,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        items = result.get("Items", [])

        children: list[BrowseMedia] = []
        for item in items:
            children.append(self._album_to_browse_media(item))

        base_id = encode_content_id("musicgenre", library_id, genre_id)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.MUSIC,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.GENRE,
            media_content_id=base_id,
            media_content_type=MediaType.MUSIC,
            title=await async_browse_title(self.hass, "genre"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_music_playlists(
        self, user_id: str, library_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse music playlists.

        Args:
            user_id: The user ID for API calls.
            library_id: The music library ID.

        Returns:
            BrowseMedia with playlists as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        result = await client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Playlist",
            recursive=True,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        validate_browse_items(result)
        items = result.get("Items", [])

        children: list[BrowseMedia] = []
        for item in items:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("musicplaylists", library_id)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.PLAYLIST,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.PLAYLIST,
            title=await async_browse_title(self.hass, "playlists"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_series(self, user_id: str, series_id: str) -> BrowseMedia:
        """Browse a TV series - show seasons.

        Args:
            user_id: The user ID for API calls.
            series_id: The series ID.

        Returns:
            BrowseMedia with seasons as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        seasons = await client.async_get_seasons(user_id, series_id)

        children: list[BrowseMedia] = []
        for season in seasons:
            children.append(self._season_to_browse_media(season, series_id))

        return BrowseMedia(
            media_class=MediaClass.TV_SHOW,
            media_content_id=encode_content_id("series", series_id),
            media_content_type=MediaType.TVSHOW,
            title=await async_browse_title(self.hass, "series"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_season(
        self, user_id: str, series_id: str, season_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse a TV season - show episodes.

        Args:
            user_id: The user ID for API calls.
            series_id: The series ID.
            season_id: The season ID.

        Returns:
            BrowseMedia with episodes as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        result = await client.async_get_items(
            user_id,
            parent_id=season_id,
            include_item_types="Episode",
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        episodes = result.get("Items", [])

        children: list[BrowseMedia] = []
        for episode in episodes:
            children.append(self._item_to_browse_media(episode))

        base_id = encode_content_id("season", series_id, season_id)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.TVSHOW,
                start_index,
                has_next_page(episodes, result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.SEASON,
            media_content_id=base_id,
            media_content_type=MediaType.TVSHOW,
            title=await async_browse_title(self.hass, "season"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_artist(self, user_id: str, artist_id: str) -> BrowseMedia:
        """Browse a music artist - show albums.

        Args:
            user_id: The user ID for API calls.
            artist_id: The artist ID.

        Returns:
            BrowseMedia with albums as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        albums = await client.async_get_artist_albums(user_id, artist_id)

        children: list[BrowseMedia] = []
        for album in albums:
            children.append(self._album_to_browse_media(album))

        return BrowseMedia(
            media_class=MediaClass.ARTIST,
            media_content_id=encode_content_id("artist", artist_id),
            media_content_type=MediaType.MUSIC,
            title=await async_browse_title(self.hass, "artist"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_album(
        self, user_id: str, album_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse a music album - show tracks.

        Args:
            user_id: The user ID for API calls.
            album_id: The album ID.

        Returns:
            BrowseMedia with tracks as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        result = await client.async_get_items(
            user_id,
            parent_id=album_id,
            include_item_types="Audio",
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        tracks = result.get("Items", [])

        children: list[BrowseMedia] = []
        for track in tracks:
            children.append(self._track_to_browse_media(track))

        base_id = encode_content_id("album", album_id)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.MUSIC,
                start_index,
                has_next_page(tracks, result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.ALBUM,
            media_content_id=base_id,
            media_content_type=MediaType.MUSIC,
            title=await async_browse_title(self.hass, "album"),
            can_play=True,  # Albums can be played (queues all tracks)
            can_expand=True,
            children=children,
        )

    async def _async_browse_playlist(
        self, user_id: str, playlist_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse a playlist - show items.

        Args:
            user_id: The user ID for API calls.
            playlist_id: The playlist ID.

        Returns:
            BrowseMedia with playlist items as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        items = await client.async_get_playlist_items(
            user_id, playlist_id, start_index=start_index, limit=BROWSE_PAGE_SIZE + 1
        )

        children: list[BrowseMedia] = []
        for item in items[:BROWSE_PAGE_SIZE]:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("playlist", playlist_id)
        children.extend(
            await self._async_page_nodes(
                base_id, MediaType.PLAYLIST, start_index, len(items) > BROWSE_PAGE_SIZE
            )
        )

        return BrowseMedia(
            media_class=MediaClass.PLAYLIST,
            media_content_id=base_id,
            media_content_type=MediaType.PLAYLIST,
            title=await async_browse_title(self.hass, "playlist"),
            can_play=True,  # Playlists can be played (queues all items)
            can_expand=True,
            children=children,
        )

    async def _async_browse_collection(
        self, user_id: str, collection_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse a collection (BoxSet) - show items.

        Args:
            user_id: The user ID for API calls.
            collection_id: The collection ID.

        Returns:
            BrowseMedia with collection items as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        items = await client.async_get_collection_items(
            user_id, collection_id, start_index=start_index, limit=BROWSE_PAGE_SIZE + 1
        )

        children: list[BrowseMedia] = []
        for item in items[:BROWSE_PAGE_SIZE]:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("collection", collection_id)
        children.extend(
            await self._async_page_nodes(
                base_id, MediaType.VIDEO, start_index, len(items) > BROWSE_PAGE_SIZE
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.VIDEO,
            title=await async_browse_title(self.hass, "collection"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_livetv(self, user_id: str) -> BrowseMedia:
        """Browse Live TV - show channels.

        Args:
            user_id: The user ID for API calls.

        Returns:
            BrowseMedia with Live TV channels as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        channels = await client.async_get_live_tv_channels(user_id)

        children: list[BrowseMedia] = []
        for channel in channels:
            children.append(self._item_to_browse_media(channel))

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("livetv"),
            media_content_type=MediaType.CHANNEL,
            title=await async_browse_title(self.hass, "live_tv"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    def _library_to_browse_media(self, library: EmbyLibraryItem) -> BrowseMedia:
        """Convert a library item to BrowseMedia.

        Args:
            library: The library item from API.

        Returns:
            BrowseMedia representation of the library.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator

        # Get thumbnail if available
        thumbnail: str | None = None
        image_tags = library.get("ImageTags", {})
        if "Primary" in image_tags:
            thumbnail = coordinator.get_image_url(
                library["Id"], image_type="Primary", tag=image_tags["Primary"]
            )

        # Use special content types for each library type
        collection_type = library.get("CollectionType", "")
        if collection_type == "music":
            content_id = encode_content_id("musiclibrary", library["Id"])
            media_content_type = MediaType.MUSIC
        elif collection_type == "livetv":
            content_id = encode_content_id("livetv")
            media_content_type = MediaType.CHANNEL
        elif collection_type == "movies":
            content_id = encode_content_id("movielibrary", library["Id"])
            media_content_type = MediaType.VIDEO
        elif collection_type == "tvshows":
            content_id = encode_content_id("tvlibrary", library["Id"])
            media_content_type = MediaType.VIDEO
        else:
            content_id = encode_content_id("library", library["Id"])
            media_content_type = MediaType.VIDEO

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=content_id,
            media_content_type=media_content_type,
            title=library["Name"],
            can_play=False,
            can_expand=True,
            thumbnail=thumbnail,
        )

    def _item_to_browse_media(self, item: EmbyBrowseItem) -> BrowseMedia:
        """Convert an Emby item to BrowseMedia.

        Args:
            item: The item from API.

        Returns:
            BrowseMedia representation of the item.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator

        item_type = item.get("Type", "Unknown")
        media_class = emby_type_to_media_class(item_type)
        can_play = can_play_emby_type(item_type)
        can_expand = can_expand_emby_type(item_type)

        # Determine content ID based on type
        if item_type == "Series":
            content_id = encode_content_id("series", item["Id"])
        elif item_type == "MusicArtist":
            content_id = encode_content_id("artist", item["Id"])
        elif item_type == "MusicAlbum":
            content_id = encode_content_id("album", item["Id"])
        elif item_type == "Playlist":
            content_id = encode_content_id("playlist", item["Id"])
        elif item_type == "BoxSet":
            content_id = encode_content_id("collection", item["Id"])
        elif item_type in ("Movie", "Video", "Episode", "Audio", "TvChannel"):
            content_id = encode_content_id("item", item["Id"])
        else:
            content_id = encode_content_id("library", item["Id"])

        # Get thumbnail if available
        thumbnail: str | None = None
        image_tags = item.get("ImageTags", {})
        if "Primary" in image_tags:
            thumbnail = coordinator.get_image_url(
                item["Id"], image_type="Primary", tag=image_tags["Primary"]
            )

        return BrowseMedia(
            media_class=media_class,
            media_content_id=content_id,
            media_content_type=MediaType.VIDEO,
            title=item["Name"],
            can_play=can_play,
            can_expand=can_expand,
            thumbnail=thumbnail,
        )

    def _season_to_browse_media(self, season: EmbyBrowseItem, series_id: str) -> BrowseMedia:
        """Convert a season item to BrowseMedia.

        Args:
            season: The season item from API.
            series_id: The parent series ID.

        Returns:
            BrowseMedia representation of the season.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator

        # Get thumbnail if available
        thumbnail: str | None = None
        image_tags = season.get("ImageTags", {})
        if "Primary" in image_tags:
            thumbnail = coordinator.get_image_url(
                season["Id"], image_type="Primary", tag=image_tags["Primary"]
            )

        return BrowseMedia(
            media_class=MediaClass.SEASON,
            media_content_id=encode_content_id("season", series_id, season["Id"]),
            media_content_type=MediaType.TVSHOW,
            title=season["Name"],
            can_play=False,
            can_expand=True,
            thumbnail=thumbnail,
        )

    def _album_to_browse_media(self, album: EmbyBrowseItem) -> BrowseMedia:
        """Convert a music album item to BrowseMedia.

        Args:
            album: The album item from API.

        Returns:
            BrowseMedia representation of the album.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator

        # Get thumbnail if available
        thumbnail: str | None = None
        image_tags = album.get("ImageTags", {})
        if "Primary" in image_tags:
            thumbnail = coordinator.get_image_url(
                album["Id"], image_type="Primary", tag=image_tags["Primary"]
            )

        return BrowseMedia(
            media_class=MediaClass.ALBUM,
            media_content_id=encode_content_id("album", album["Id"]),
            media_content_type=MediaType.MUSIC,
            title=album["Name"],
            can_play=True,  # Albums can be played (queues all tracks)
            can_expand=True,
            thumbnail=thumbnail,
        )

    def _track_to_browse_media(self, track: EmbyBrowseItem) -> BrowseMedia:
        """Convert a music track item to BrowseMedia.

        Args:
            track: The track item from API.

        Returns:
            BrowseMedia representation of the track.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator

        # Get thumbnail if available
        thumbnail: str | None = None
        image_tags = track.get("ImageTags", {})
        if "Primary" in image_tags:
            thumbnail = coordinator.get_image_url(
                track["Id"], image_type="Primary", tag=image_tags["Primary"]
            )

        return BrowseMedia(
            media_class=MediaClass.TRACK,
            media_content_id=encode_content_id("item", track["Id"]),
            media_content_type=MediaType.MUSIC,
            title=track["Name"],
            can_play=True,
            can_expand=False,
            thumbnail=thumbnail,
        )

    # -------------------------------------------------------------------------
    # Movie Library Browsing Methods
    # -------------------------------------------------------------------------

    async def _async_browse_movie_library(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse a movies library - show category menu.

        Movies libraries show categories (A-Z, Year, Decade, Genre, Collections)
        to organize large collections effectively.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.

        Returns:
            BrowseMedia with categories as children.
        """
        labels = await async_browse_labels(self.hass)
        categories = [
            ("A-Z", "movieaz", MediaClass.DIRECTORY),
            (labels["year"], "movieyear", MediaClass.DIRECTORY),
            (labels["decade"], "moviedecade", MediaClass.DIRECTORY),
            (labels["genre"], "moviegenre", MediaClass.DIRECTORY),
            (labels["studio"], "moviestudio", MediaClass.DIRECTORY),
            (labels["people"], "moviepeople", MediaClass.DIRECTORY),
            (labels["tags"], "movietags", MediaClass.DIRECTORY),
            (labels["collections"], "moviecollection", MediaClass.DIRECTORY),
            (
                await async_flat_library_title(self.hass, "allmovies"),
                "allmovies",
                MediaClass.DIRECTORY,
            ),
        ]

        children: list[BrowseMedia] = []
        for title, content_type, media_class in categories:
            children.append(
                BrowseMedia(
                    media_class=media_class,
                    media_content_id=encode_content_id(content_type, library_id),
                    media_content_type=MediaType.VIDEO,
                    title=title,
                    can_play=False,
                    can_expand=True,
                    thumbnail=None,
                )
            )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("movielibrary", library_id),
            media_content_type=MediaType.VIDEO,
            title=labels["movies_library"],
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movie_az(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse movies A-Z - show letter menu.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.

        Returns:
            BrowseMedia with A-Z letters as children.
        """
        children = self._build_letter_menu("movieazletter", library_id, MediaType.VIDEO)

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("movieaz", library_id),
            media_content_type=MediaType.VIDEO,
            title="A-Z",
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movies_by_letter(
        self, user_id: str, library_id: str, letter: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse movies starting with a specific letter.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.
            letter: The letter to filter by (# for numbers/symbols).

        Returns:
            BrowseMedia with filtered movies as children.
        """
        return await self._async_browse_items_by_letter(
            user_id=user_id,
            library_id=library_id,
            letter=letter,
            item_type="Movie",
            content_id_type="movieazletter",
            media_content_type=MediaType.VIDEO,
            partition_title_key="movies_partition",
            start_index=start_index,
        )

    async def _async_browse_movie_years(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse movie years - show year list.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.

        Returns:
            BrowseMedia with years as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        children: list[BrowseMedia] = []
        years = await client.async_get_years(
            user_id,
            parent_id=library_id,
            include_item_types="Movie",
        )

        for year in years:
            children.append(
                BrowseMedia(
                    media_class=MediaClass.DIRECTORY,
                    media_content_id=encode_content_id("movieyearitems", library_id, year["Name"]),
                    media_content_type=MediaType.VIDEO,
                    title=year["Name"],
                    can_play=False,
                    can_expand=True,
                    thumbnail=None,
                )
            )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("movieyear", library_id),
            media_content_type=MediaType.VIDEO,
            title=await async_browse_title(self.hass, "year"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movies_by_year(
        self, user_id: str, library_id: str, year: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse movies from a specific year.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.
            year: The year to filter by.

        Returns:
            BrowseMedia with movies from that year as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        children: list[BrowseMedia] = []
        result = await client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Movie",
            recursive=True,
            years=year,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        items = result.get("Items", [])

        for item in items:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("movieyearitems", library_id, year)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.VIDEO,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.VIDEO,
            title=await async_browse_title(self.hass, "movies_partition", partition=year),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movie_decades(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse movie decades - show decade menu.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.

        Returns:
            BrowseMedia with decades as children.
        """
        children = self._build_decade_menu("moviedecadeitems", library_id, MediaType.VIDEO)

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("moviedecade", library_id),
            media_content_type=MediaType.VIDEO,
            title=await async_browse_title(self.hass, "decade"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movies_by_decade(
        self, user_id: str, library_id: str, decade: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse movies from a specific decade.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.
            decade: The decade start year (e.g., "1990" for 1990s).

        Returns:
            BrowseMedia with movies from that decade as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        # Build year range for decade (e.g., 1990-1999)
        decade_start = int(decade)
        year_list = ",".join(str(y) for y in range(decade_start, decade_start + 10))

        result = await client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Movie",
            recursive=True,
            years=year_list,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        items = result.get("Items", [])

        children: list[BrowseMedia] = []
        for item in items:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("moviedecadeitems", library_id, decade)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.VIDEO,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.VIDEO,
            title=await async_browse_title(self.hass, "movies_partition", partition=f"{decade}s"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movie_genres(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse movie genres - show genre list.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.

        Returns:
            BrowseMedia with genres as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        genres = await client.async_get_genres(
            user_id,
            parent_id=library_id,
            include_item_types="Movie",
        )

        children: list[BrowseMedia] = []
        for genre in genres:
            children.append(
                BrowseMedia(
                    media_class=MediaClass.GENRE,
                    media_content_id=encode_content_id("moviegenreitems", library_id, genre["Id"]),
                    media_content_type=MediaType.VIDEO,
                    title=genre["Name"],
                    can_play=False,
                    can_expand=True,
                    thumbnail=None,
                )
            )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("moviegenre", library_id),
            media_content_type=MediaType.VIDEO,
            title=await async_browse_title(self.hass, "genre"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movies_by_genre(
        self, user_id: str, library_id: str, genre_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse movies in a specific genre.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.
            genre_id: The genre ID to filter by.

        Returns:
            BrowseMedia with movies in that genre as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        result = await client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Movie",
            recursive=True,
            genre_ids=genre_id,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        items = result.get("Items", [])

        children: list[BrowseMedia] = []
        for item in items:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("moviegenreitems", library_id, genre_id)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.VIDEO,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.VIDEO,
            title=await async_browse_title(self.hass, "movies_by_genre"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movie_collections(
        self, user_id: str, library_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse movie collections (BoxSets) in the library.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.

        Returns:
            BrowseMedia with collections as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        result = await client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="BoxSet",
            recursive=True,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        items = result.get("Items", [])

        children: list[BrowseMedia] = []
        for item in items:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("moviecollection", library_id)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.VIDEO,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.VIDEO,
            title=await async_browse_title(self.hass, "collections"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movie_studios(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse movie studios - show studio list.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.

        Returns:
            BrowseMedia with studios as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        studios = await client.async_get_studios(
            user_id,
            parent_id=library_id,
            include_item_types="Movie",
        )

        children: list[BrowseMedia] = []
        for studio in studios:
            children.append(
                BrowseMedia(
                    media_class=MediaClass.DIRECTORY,
                    media_content_id=encode_content_id(
                        "moviestudioitems", library_id, studio["Id"]
                    ),
                    media_content_type=MediaType.VIDEO,
                    title=studio["Name"],
                    can_play=False,
                    can_expand=True,
                    thumbnail=None,
                )
            )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("moviestudio", library_id),
            media_content_type=MediaType.VIDEO,
            title=await async_browse_title(self.hass, "studio"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movies_by_studio(
        self, user_id: str, library_id: str, studio_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse movies from a specific studio.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.
            studio_id: The studio ID to filter by.

        Returns:
            BrowseMedia with movies from that studio as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        result = await client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Movie",
            recursive=True,
            studio_ids=studio_id,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        items = result.get("Items", [])

        children: list[BrowseMedia] = []
        for item in items:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("moviestudioitems", library_id, studio_id)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.VIDEO,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.VIDEO,
            title=await async_browse_title(self.hass, "movies_by_studio"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movie_people(
        self, user_id: str, library_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse people (actors, directors, writers) in movie library.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.

        Returns:
            BrowseMedia with person list as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        # Fetch persons from movie library
        result = await client.async_get_persons(
            user_id,
            parent_id=library_id,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        persons = result.get("Items", [])

        labels = await async_browse_labels(self.hass)
        children: list[BrowseMedia] = []
        for person in persons:
            children.append(self._person_to_browse_media(person, library_id, labels["unknown"]))

        base_id = encode_content_id("moviepeople", library_id)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.VIDEO,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.VIDEO,
            title=labels["people"],
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_person(
        self, user_id: str, library_id: str, person_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse a person's filmography.

        Args:
            user_id: The user ID for API calls.
            person_id: The person ID.
            library_id: The library ID for filtering.

        Returns:
            BrowseMedia with person's works as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        result = await client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Movie,Series",
            recursive=True,
            person_ids=person_id,
            start_index=start_index,
            limit=BROWSE_PAGE_SIZE,
        )
        items = result.get("Items", [])

        children: list[BrowseMedia] = []
        for item in items:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("person", library_id, person_id)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.VIDEO,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.VIDEO,
            title=await async_browse_title(self.hass, "filmography"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    def _person_to_browse_media(
        self, person: EmbyPerson, library_id: str, unknown_name: str
    ) -> BrowseMedia:
        """Convert a person item to BrowseMedia.

        Args:
            person: The person from API.
            library_id: The library ID for content_id.
            unknown_name: Localized fallback when Emby did not return a name.

        Returns:
            BrowseMedia representation of the person.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator

        # Get thumbnail if available
        thumbnail: str | None = None
        image_tags = person.get("ImageTags", {})
        if isinstance(image_tags, dict) and "Primary" in image_tags:
            person_id = str(person.get("Id", ""))
            thumbnail = coordinator.get_image_url(
                person_id, image_type="Primary", tag=str(image_tags["Primary"])
            )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("person", library_id, str(person.get("Id", ""))),
            media_content_type=MediaType.VIDEO,
            title=str(person.get("Name", unknown_name)),
            can_play=False,
            can_expand=True,
            thumbnail=thumbnail,
        )

    async def _async_browse_movie_tags(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse tags in movie library.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.

        Returns:
            BrowseMedia with tags as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        # Fetch tags from movie library
        tags = await client.async_get_tags(
            user_id,
            parent_id=library_id,
            include_item_types="Movie",
        )

        children: list[BrowseMedia] = []
        for tag in tags:
            children.append(
                BrowseMedia(
                    media_class=MediaClass.DIRECTORY,
                    media_content_id=encode_content_id("movietag", library_id, tag["Id"]),
                    media_content_type=MediaType.VIDEO,
                    title=tag["Name"],
                    can_play=False,
                    can_expand=True,
                    thumbnail=None,
                )
            )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("movietags", library_id),
            media_content_type=MediaType.VIDEO,
            title=await async_browse_title(self.hass, "tags"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_movies_by_tag(
        self, user_id: str, library_id: str, tag_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse movies with a specific tag.

        Args:
            user_id: The user ID for API calls.
            library_id: The movies library ID.
            tag_id: The tag ID to filter by.

        Returns:
            BrowseMedia with movies having that tag as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        result = await client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Movie",
            recursive=True,
            tag_ids=tag_id,
            start_index=start_index,
            limit=BROWSE_PAGE_SIZE,
        )
        items = result.get("Items", [])

        children: list[BrowseMedia] = []
        for item in items:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("movietag", library_id, tag_id)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.VIDEO,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.VIDEO,
            title=await async_browse_title(self.hass, "movies_by_tag"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    # -------------------------------------------------------------------------
    # TV Show Library Browsing Methods
    # -------------------------------------------------------------------------

    async def _async_browse_tv_library(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse a TV shows library - show category menu.

        TV libraries show categories (A-Z, Year, Decade, Genre)
        to organize large collections effectively.

        Args:
            user_id: The user ID for API calls.
            library_id: The TV shows library ID.

        Returns:
            BrowseMedia with categories as children.
        """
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

        children: list[BrowseMedia] = []
        for title, content_type, media_class in categories:
            children.append(
                BrowseMedia(
                    media_class=media_class,
                    media_content_id=encode_content_id(content_type, library_id),
                    media_content_type=MediaType.TVSHOW,
                    title=title,
                    can_play=False,
                    can_expand=True,
                    thumbnail=None,
                )
            )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("tvlibrary", library_id),
            media_content_type=MediaType.TVSHOW,
            title=labels["tv_library"],
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_az(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse TV shows A-Z - show letter menu.

        Args:
            user_id: The user ID for API calls.
            library_id: The TV shows library ID.

        Returns:
            BrowseMedia with A-Z letters as children.
        """
        children = self._build_letter_menu("tvazletter", library_id, MediaType.TVSHOW)

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("tvaz", library_id),
            media_content_type=MediaType.TVSHOW,
            title="A-Z",
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_by_letter(
        self, user_id: str, library_id: str, letter: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse TV shows starting with a specific letter.

        Args:
            user_id: The user ID for API calls.
            library_id: The TV shows library ID.
            letter: The letter to filter by (# for numbers/symbols).

        Returns:
            BrowseMedia with filtered TV shows as children.
        """
        return await self._async_browse_items_by_letter(
            user_id=user_id,
            library_id=library_id,
            letter=letter,
            item_type="Series",
            content_id_type="tvazletter",
            media_content_type=MediaType.TVSHOW,
            partition_title_key="tv_partition",
            start_index=start_index,
        )

    async def _async_browse_tv_years(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse TV show years - show year list.

        Args:
            user_id: The user ID for API calls.
            library_id: The TV shows library ID.

        Returns:
            BrowseMedia with years as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        children: list[BrowseMedia] = []
        years = await client.async_get_years(
            user_id,
            parent_id=library_id,
            include_item_types="Series",
        )

        for year in years:
            children.append(
                BrowseMedia(
                    media_class=MediaClass.DIRECTORY,
                    media_content_id=encode_content_id("tvyearitems", library_id, year["Name"]),
                    media_content_type=MediaType.TVSHOW,
                    title=year["Name"],
                    can_play=False,
                    can_expand=True,
                    thumbnail=None,
                )
            )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("tvyear", library_id),
            media_content_type=MediaType.TVSHOW,
            title=await async_browse_title(self.hass, "year"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_by_year(
        self, user_id: str, library_id: str, year: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse TV shows from a specific year.

        Args:
            user_id: The user ID for API calls.
            library_id: The TV shows library ID.
            year: The year to filter by.

        Returns:
            BrowseMedia with TV shows from that year as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        children: list[BrowseMedia] = []
        result = await client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Series",
            recursive=True,
            years=year,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        items = result.get("Items", [])

        for item in items:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("tvyearitems", library_id, year)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.TVSHOW,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.TVSHOW,
            title=await async_browse_title(self.hass, "tv_partition", partition=year),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_decades(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse TV show decades - show decade menu.

        Args:
            user_id: The user ID for API calls.
            library_id: The TV shows library ID.

        Returns:
            BrowseMedia with decades as children.
        """
        children = self._build_decade_menu("tvdecadeitems", library_id, MediaType.TVSHOW)

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("tvdecade", library_id),
            media_content_type=MediaType.TVSHOW,
            title=await async_browse_title(self.hass, "decade"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_by_decade(
        self, user_id: str, library_id: str, decade: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse TV shows from a specific decade.

        Args:
            user_id: The user ID for API calls.
            library_id: The TV shows library ID.
            decade: The decade start year (e.g., "1990" for 1990s).

        Returns:
            BrowseMedia with TV shows from that decade as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        # Build year range for decade (e.g., 1990-1999)
        decade_start = int(decade)
        year_list = ",".join(str(y) for y in range(decade_start, decade_start + 10))

        result = await client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Series",
            recursive=True,
            years=year_list,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        items = result.get("Items", [])

        children: list[BrowseMedia] = []
        for item in items:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("tvdecadeitems", library_id, decade)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.TVSHOW,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.TVSHOW,
            title=await async_browse_title(self.hass, "tv_partition", partition=f"{decade}s"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_genres(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse TV show genres - show genre list.

        Args:
            user_id: The user ID for API calls.
            library_id: The TV shows library ID.

        Returns:
            BrowseMedia with genres as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        genres = await client.async_get_genres(
            user_id,
            parent_id=library_id,
            include_item_types="Series",
        )

        children: list[BrowseMedia] = []
        for genre in genres:
            children.append(
                BrowseMedia(
                    media_class=MediaClass.GENRE,
                    media_content_id=encode_content_id("tvgenreitems", library_id, genre["Id"]),
                    media_content_type=MediaType.TVSHOW,
                    title=genre["Name"],
                    can_play=False,
                    can_expand=True,
                    thumbnail=None,
                )
            )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("tvgenre", library_id),
            media_content_type=MediaType.TVSHOW,
            title=await async_browse_title(self.hass, "genre"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_by_genre(
        self, user_id: str, library_id: str, genre_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse TV shows in a specific genre.

        Args:
            user_id: The user ID for API calls.
            library_id: The TV shows library ID.
            genre_id: The genre ID to filter by.

        Returns:
            BrowseMedia with TV shows in that genre as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        result = await client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Series",
            recursive=True,
            genre_ids=genre_id,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        items = result.get("Items", [])

        children: list[BrowseMedia] = []
        for item in items:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("tvgenreitems", library_id, genre_id)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.TVSHOW,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.TVSHOW,
            title=await async_browse_title(self.hass, "tv_by_genre"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_studios(self, user_id: str, library_id: str) -> BrowseMedia:
        """Browse TV studios/networks - show studio list.

        Args:
            user_id: The user ID for API calls.
            library_id: The TV shows library ID.

        Returns:
            BrowseMedia with studios/networks as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        studios = await client.async_get_studios(
            user_id,
            parent_id=library_id,
            include_item_types="Series",
        )

        children: list[BrowseMedia] = []
        for studio in studios:
            children.append(
                BrowseMedia(
                    media_class=MediaClass.DIRECTORY,
                    media_content_id=encode_content_id("tvstudioitems", library_id, studio["Id"]),
                    media_content_type=MediaType.TVSHOW,
                    title=studio["Name"],
                    can_play=False,
                    can_expand=True,
                    thumbnail=None,
                )
            )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=encode_content_id("tvstudio", library_id),
            media_content_type=MediaType.TVSHOW,
            title=await async_browse_title(self.hass, "studio"),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_browse_tv_by_studio(
        self, user_id: str, library_id: str, studio_id: str, *, start_index: int = 0
    ) -> BrowseMedia:
        """Browse TV shows from a specific studio/network.

        Args:
            user_id: The user ID for API calls.
            library_id: The TV shows library ID.
            studio_id: The studio/network ID to filter by.

        Returns:
            BrowseMedia with TV shows from that studio as children.
        """
        coordinator: EmbyDataUpdateCoordinator = self.coordinator
        client = coordinator.client

        result = await client.async_get_items(
            user_id,
            parent_id=library_id,
            include_item_types="Series",
            recursive=True,
            studio_ids=studio_id,
            limit=BROWSE_PAGE_SIZE,
            start_index=start_index,
        )
        items = result.get("Items", [])

        children: list[BrowseMedia] = []
        for item in items:
            children.append(self._item_to_browse_media(item))

        base_id = encode_content_id("tvstudioitems", library_id, studio_id)
        children.extend(
            await self._async_page_nodes(
                base_id,
                MediaType.TVSHOW,
                start_index,
                has_next_page(result.get("Items", []), result.get("TotalRecordCount"), start_index),
            )
        )

        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=base_id,
            media_content_type=MediaType.TVSHOW,
            title=await async_browse_title(self.hass, "tv_by_studio"),
            can_play=False,
            can_expand=True,
            children=children,
        )


__all__ = ["EmbyMediaPlayer", "async_setup_entry"]
