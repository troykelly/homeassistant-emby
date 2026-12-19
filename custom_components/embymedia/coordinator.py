"""Data update coordinator for Emby integration."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

import aiohttp
from homeassistant.const import CONF_ENTITY_ID, CONF_TYPE
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .api import EmbyClient
from .const import (
    CONF_IGNORE_WEB_PLAYERS,
    CONF_IGNORED_DEVICES,
    CONF_WEBSOCKET_INTERVAL,
    DEFAULT_IGNORE_WEB_PLAYERS,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_WEBSOCKET_INTERVAL,
    DOMAIN,
    WEB_PLAYER_CLIENTS_LOWER,
    WEBSOCKET_POLL_INTERVAL,
    EmbyConfigEntry,
    EmbyLibraryChangedData,
    EmbyNotificationData,
    EmbyUserChangedData,
)
from .exceptions import EmbyConnectionError, EmbyError
from .image_proxy import async_sign_image_path
from .metrics import MetricsCollector
from .models import EmbySession, parse_session
from .stream_proxy import async_sign_stream_path
from .websocket import (
    DEFAULT_MAX_RECONNECT_INTERVAL,
    DEFAULT_RECONNECT_INTERVAL,
    WS_CONNECT_TIMEOUT,
    EmbyWebSocket,
)

if TYPE_CHECKING:
    from .const import EmbySessionResponse

# Minimum time between WebSocket-triggered refreshes (debouncing)
WEBSOCKET_REFRESH_DEBOUNCE = timedelta(seconds=2)
SESSION_DISCOVERY_CONTEXT = "embymedia_session_discovery"

# Issue #364: coalescing window for internal LibraryChanged maintenance.
# The first change of a burst arms one flush that runs this many seconds later and
# folds every change received in the window into one pass. Documented publish latency
# for a continuous scan: a change is published no later than
#   LIBRARY_FLUSH_MAX_LATENCY_SECONDS + (duration of one library refresh in flight),
# because a flush that fires during a refresh defers to exactly one follow-up after it.
# A final change is always flushed (never dropped). External events are not coalesced.
LIBRARY_FLUSH_MAX_LATENCY_SECONDS = 5.0

# Issue #365: a pushed Sessions snapshot is fresh while its age is at most
# max(WEBSOCKET_PUSH_FRESHNESS_FLOOR, WEBSOCKET_PUSH_FRESHNESS_FACTOR x the
# configured subscription interval). The floor covers the 1.5 s default.
WEBSOCKET_PUSH_FRESHNESS_FLOOR = 5
WEBSOCKET_PUSH_FRESHNESS_FACTOR = 2

# Emby uses ticks (100 nanoseconds) for time tracking
EMBY_TICKS_PER_SECOND = 10_000_000

# Maximum seconds between playback progress updates to count as real playback
# Larger gaps indicate seeks rather than actual watch time
MAX_PLAYBACK_DELTA_SECONDS = 60

# Default maximum age in seconds for stale playback session cleanup (1 hour)
DEFAULT_STALE_SESSION_MAX_AGE = 3600

# Issue #373: a playback record not refreshed within this monotonic window is
# reaped unless the authoritative Sessions snapshot still lists it as active.
STALE_PLAYBACK_WINDOW_SECONDS = DEFAULT_STALE_SESSION_MAX_AGE

# Disable polling after N consecutive fresh Sessions snapshots.
WEBSOCKET_STABLE_THRESHOLD = 5

# Health check interval when polling is disabled (5 minutes)
HEALTH_CHECK_INTERVAL = 300

_LOGGER = logging.getLogger(__name__)

# Float sums of fractional samples can land just under a whole second
# (e.g. ten 1.1 s samples sum to 10.999999999999998). Adding this epsilon
# before truncation presents those totals as the intended whole second (#439).
_WHOLE_SECOND_EPSILON = 1e-6


def _whole_seconds(seconds: float) -> int:
    """Return presented whole seconds, absorbing sub-microsecond float error (#439)."""
    return int(seconds + _WHOLE_SECOND_EPSILON)


def _telemetry_session_key(session: EmbySession, used: set[str]) -> str:
    """Return a stable telemetry identity without including mutable class data."""
    base = session.session_id or f"device:{session.device_id}"
    key = base
    if key in used:
        key = f"{base}#device:{session.device_id}"
    suffix = 2
    while key in used:
        key = f"{base}#device:{session.device_id}#{suffix}"
        suffix += 1
    used.add(key)
    return key


# Issue #395: message types whose Data is a JSON object. A non-object payload
# for these is logged and skipped instead of raising out of the receive loop.
# UserDeleted is excluded: its documented Data is a bare user-id string.
_OBJECT_DATA_MESSAGE_TYPES: frozenset[str] = frozenset(
    {
        "PlaybackProgress",
        "PlaybackStarted",
        "PlaybackStopped",
        "SessionEnded",
        "LibraryChanged",
        "UserDataChanged",
        "NotificationAdded",
        "UserUpdated",
    }
)


class EmbyDataUpdateCoordinator(DataUpdateCoordinator[dict[str, EmbySession]]):
    """Coordinator for fetching Emby session data.

    This coordinator polls the Emby server for active sessions and
    maintains a dictionary mapping device_id to EmbySession.

    Using device_id (not session_id) as the key ensures entities
    persist across client reconnections.

    Attributes:
        client: The Emby API client instance.
        server_id: The Emby server ID.
        server_name: The Emby server name.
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
        scan_interval: int = DEFAULT_SCAN_INTERVAL,
        user_id: str | None = None,
    ) -> None:
        """Initialize the coordinator.

        Args:
            hass: Home Assistant instance.
            client: Emby API client.
            server_id: Unique server identifier.
            server_name: Human-readable server name.
            config_entry: Config entry for reading options.
            scan_interval: Polling interval in seconds.
            user_id: Optional user ID for user-specific context.
        """
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{server_id}",
            update_interval=timedelta(seconds=scan_interval),
            always_update=False,
        )
        self.client = client
        self.server_id = server_id
        self.server_name = server_name
        self.config_entry = config_entry
        self._user_id = user_id
        self._metrics: MetricsCollector = client.metrics
        self._previous_sessions: set[str] = set()
        self._transcoding_sessions: dict[str, EmbySession] = {}
        self._published_transcoding_sessions: dict[str, EmbySession] = {}
        self._websocket: EmbyWebSocket | None = None
        self._websocket_enabled: bool = False
        self._websocket_receive_task: asyncio.Task[None] | None = None
        self._configured_scan_interval = scan_interval
        # Resilience tracking
        self._consecutive_failures: int = 0
        self._max_consecutive_failures: int = 5
        # #375: one outage log per transition into outage, not one per poll.
        self._outage_logged: bool = False
        # Debouncing for WebSocket-triggered refreshes
        # Monotonic seconds of the last debounced WebSocket refresh (Issue #365).
        self._last_websocket_refresh: float | None = None
        # Issue #365: single in-flight reconciliation gate. At most one refresh
        # runs and one trailing refresh is kept when a trigger arrives meanwhile.
        self._reconcile_task: asyncio.Task[None] | None = None
        self._reconcile_dirty: bool = False
        # Injectable monotonic clock (seconds). Never the wall clock: a backward
        # jump must not suppress reconciliation (Issue #365).
        self._monotonic: Callable[[], float] = time.monotonic
        # Monotonic time of the last pushed Sessions frame (healthy-push freshness).
        self._last_sessions_push: float | None = None
        self._position_updated_at: dict[
            str, tuple[tuple[float, str, str | None, bool], datetime]
        ] = {}
        self._published_sessions: dict[str, EmbySession] | None = None
        # Independent of push freshness: invalidation also survives disconnects.
        self._sessions_revision: int = 0
        # Distinguish progress deltas received during a REST snapshot request.
        self._progress_revision: dict[str, int] = {}
        self._notify_recovery: bool = False
        self._pending_changed_devices: set[str] = set()
        # Timer for a debounced progress reconciliation that a window dropped.
        self._debounce_unsub: CALLBACK_TYPE | None = None
        # Issue #364: one entry-owned pending flush for LibraryChanged maintenance.
        # Bounded state: a dirty flag and at most one timer, never per-event entries.
        self._library_flush_unsub: CALLBACK_TYPE | None = None
        self._library_dirty_all: bool = False
        self._library_refresh_task: asyncio.Task[None] | None = None
        # Playback tracking (Phase 18) - per user
        # Key is "{user_id}:{session_id}" to track per-user sessions
        self._playback_sessions: dict[str, dict[str, int | str | float]] = {}
        # Issue #373: explicit DeviceId -> tracking keys index. Device-end cleanup
        # is an exact keyed lookup instead of a substring scan over every record.
        self._device_index: dict[str, set[str]] = {}
        # Per-user watch time: user_id -> seconds watched today. Kept as float
        # seconds so sub-second deltas (e.g. 1.5 s push intervals) accumulate
        # exactly; presented as whole seconds by the accessors below (#355).
        self._user_watch_times: dict[str, float] = {}
        self._last_reset_date: date = self._local_today()
        # WebSocket stability tracking (Issue #287)
        self._ws_consecutive_success: int = 0
        self._polling_disabled: bool = False
        self._health_check_task: asyncio.Task[None] | None = None
        self._push_expiry_unsub: CALLBACK_TYPE | None = None

    @property
    def transcoding_sessions(self) -> dict[str, EmbySession] | None:
        """Return all sessions for transcoding telemetry, before entity filters."""
        if self.data is None or not self.last_update_success:
            return None
        return self._transcoding_sessions

    @property
    def user_id(self) -> str | None:
        """Return the configured user ID.

        Returns:
            User ID if configured, None otherwise.
        """
        return self._user_id

    @property
    def websocket(self) -> EmbyWebSocket | None:
        """Return the WebSocket client instance."""
        return self._websocket

    @property
    def websocket_enabled(self) -> bool:
        """Return True if WebSocket is enabled."""
        return self._websocket_enabled

    @property
    def ignore_web_players(self) -> bool:
        """Return True if web browser players should be ignored."""
        return bool(
            self.config_entry.options.get(CONF_IGNORE_WEB_PLAYERS, DEFAULT_IGNORE_WEB_PLAYERS)
        )

    @property
    def ignored_devices(self) -> frozenset[str]:
        """Return the lowercase device names from the Ignored devices option.

        The option is a comma-separated string (#329). Entries are trimmed,
        matched case-insensitively, and empty entries are dropped.
        """
        # A coordinator without a real entry options mapping has nothing to ignore.
        options = getattr(self.config_entry, "options", None)
        if not isinstance(options, Mapping):
            return frozenset()
        raw = str(options.get(CONF_IGNORED_DEVICES, "") or "")
        return frozenset(name.strip().lower() for name in raw.split(",") if name.strip())

    def _is_ignored_device(self, session: EmbySession) -> bool:
        """Return True when a session's device is in the Ignored devices option (#329).

        Shared by the REST polling and WebSocket push paths so the rule cannot diverge.
        """
        return session.device_name.strip().lower() in self.ignored_devices

    @property
    def daily_watch_time(self) -> int:
        """Return total watch time today in whole seconds (all users combined).

        Returns:
            Total seconds of video watched today, whole seconds.
        """
        return _whole_seconds(sum(self._user_watch_times.values()))

    @property
    def user_watch_times(self) -> dict[str, int]:
        """Return per-user watch times.

        Returns:
            Dictionary mapping user_id to whole seconds watched today.
        """
        return {
            user_id: _whole_seconds(seconds) for user_id, seconds in self._user_watch_times.items()
        }

    def get_user_watch_time(self, user_id: str) -> int:
        """Return watch time for a specific user.

        Args:
            user_id: The Emby user ID.

        Returns:
            Whole seconds watched today by the specified user.
        """
        return _whole_seconds(self._user_watch_times.get(user_id, 0.0))

    @staticmethod
    def _local_today() -> date:
        """Return today's date in the Home Assistant local time zone (#355)."""
        return dt_util.now().date()

    def _roll_over_if_new_day(self) -> None:
        """Reset daily watch time when the Home Assistant local date changes.

        Runs on every coordinator refresh, independent of playback, so an idle
        server clears yesterday's total at local midnight. Notifies listeners
        when a non-zero total is cleared so the sensor reflects the reset.
        """
        today = self._local_today()
        if today == self._last_reset_date:
            return
        had_watch_time = bool(self._user_watch_times)
        self._user_watch_times.clear()
        self._last_reset_date = today
        if had_watch_time:
            self.async_update_listeners()

    @property
    def playback_sessions(self) -> dict[str, dict[str, int | str | float]]:
        """Return currently tracked playback sessions.

        Returns:
            Dictionary mapping session IDs to session tracking data.
        """
        return self._playback_sessions

    # Class constant for WebSocket stability threshold
    WEBSOCKET_STABLE_THRESHOLD: int = WEBSOCKET_STABLE_THRESHOLD

    @property
    def polling_disabled(self) -> bool:
        """Return True if polling is disabled (WebSocket stable).

        Returns:
            True if WebSocket is stable and polling is disabled.
        """
        return self._polling_disabled

    def _on_websocket_message_success(self) -> None:
        """Handle successful WebSocket message receipt.

        Increments the consecutive success counter and disables
        polling if the stability threshold is reached.
        """
        self._ws_consecutive_success += 1
        if (
            self._ws_consecutive_success >= WEBSOCKET_STABLE_THRESHOLD
            and not self._polling_disabled
        ):
            self._disable_polling()

    def _on_websocket_error(self) -> None:
        """Handle WebSocket error.

        Resets the consecutive success counter and re-enables polling.
        """
        self._ws_consecutive_success = 0
        if self._polling_disabled:
            self._enable_polling()

    def _disable_polling(self) -> None:
        """Disable polling when WebSocket is stable.

        Sets update_interval to None to stop polling and schedules
        periodic health checks instead.
        """
        self._polling_disabled = True
        self.update_interval = None  # type: ignore[misc]
        # Core's update_interval setter does not cancel a pending timer.
        self._async_unsub_refresh()
        _LOGGER.info(
            "WebSocket stable after %d messages, disabling polling for %s",
            self._ws_consecutive_success,
            self.server_name,
        )
        # Schedule health checks
        self._schedule_health_check()

    def _enable_polling(self, use_websocket_interval: bool = False) -> None:
        """Re-enable polling when WebSocket becomes unstable.

        Restores the update_interval and cancels health check task.

        Args:
            use_websocket_interval: If True, use the WebSocket poll interval.
                If False (default), use the configured scan interval.
        """
        self._polling_disabled = False
        previous_interval = self.update_interval
        # #375: re-enabling polling follows a failure; re-arm the outage log.
        self._outage_logged = False
        if use_websocket_interval:
            self.update_interval = timedelta(seconds=WEBSOCKET_POLL_INTERVAL)  # type: ignore[misc]
        else:
            self.update_interval = timedelta(seconds=self._configured_scan_interval)  # type: ignore[misc]
        _LOGGER.info(
            "Re-enabling polling for %s (interval: %s)",
            self.server_name,
            self.update_interval,
        )
        # Cancel health check task
        if self._health_check_task is not None:
            self._health_check_task.cancel()
            self._health_check_task = None
        self._cancel_push_expiry()
        if self._listeners and (
            previous_interval != self.update_interval or self._unsub_refresh is None
        ):
            self._schedule_refresh()

    @callback
    def _schedule_refresh(self) -> None:
        """Do not re-arm polling when an outstanding refresh finishes after unload."""
        if not self._shutdown_requested:
            super()._schedule_refresh()

    def _cancel_push_expiry(self) -> None:
        """Cancel the timer that guards polling suppression."""
        if self._push_expiry_unsub is not None:
            self._push_expiry_unsub()
            self._push_expiry_unsub = None

    @callback
    def _check_push_expiry(self, _now: datetime) -> None:
        """Restore REST polling when the stream stops delivering Sessions snapshots."""
        self._push_expiry_unsub = None
        age = (
            self._monotonic() - self._last_sessions_push
            if self._last_sessions_push is not None
            else float("inf")
        )
        remaining = self._push_freshness_seconds() - age
        if age < 0 or remaining <= 0:
            self._on_websocket_error()
        else:
            self._push_expiry_unsub = async_call_later(
                self.hass, remaining, self._check_push_expiry
            )

    def _schedule_health_check(self) -> None:
        """Schedule periodic health checks while polling is disabled."""
        if self._health_check_task is not None:
            self._health_check_task.cancel()

        async def _health_check_loop() -> None:
            """Run health checks periodically."""
            while self._polling_disabled:
                await asyncio.sleep(HEALTH_CHECK_INTERVAL)
                if self._polling_disabled:
                    await self.async_health_check()

        # PATCH: run as background task so HA startup does not wait on this endless loop
        self._health_check_task = self.config_entry.async_create_background_task(
            self.hass, _health_check_loop(), name="embymedia_health_check"
        )

    async def async_health_check(self) -> None:
        """Perform a lightweight health check.

        Uses ping to verify server connectivity without fetching full session data.
        If the health check fails, polling is re-enabled.
        """
        try:
            await self.client.async_ping()
            self._outage_logged = False
            _LOGGER.debug("Health check passed for %s", self.server_name)
        except EmbyConnectionError as err:
            # #375: log the transition into outage once, not on every failed poll.
            if not self._outage_logged:
                self._outage_logged = True
                _LOGGER.warning(
                    "Health check failed for %s: %s - re-enabling polling",
                    self.server_name,
                    err,
                )
            else:
                _LOGGER.debug("Health check still failing for %s: %s", self.server_name, err)
            self._on_websocket_error()
        except EmbyError as err:
            _LOGGER.warning(
                "Health check error for %s: %s",
                self.server_name,
                err,
            )
            self._on_websocket_error()

    def _is_web_player(self, session: EmbySession) -> bool:
        """Check if a session is from a web browser.

        Uses O(1) lookup with pre-computed lowercase set for efficiency.

        Args:
            session: The session to check.

        Returns:
            True if the session is from a web browser client.
        """
        client_name = session.client_name.lower()
        return client_name in WEB_PLAYER_CLIENTS_LOWER

    def _apply_complete_progress_delta(self, data: Mapping[str, object]) -> bool:
        """Apply a complete progress frame to the currently published session (#492).

        Progress notifications often omit session metadata. Never guess which
        session/item they refer to: update only on a fully identified frame whose
        device, user and item match the current healthy snapshot. PlaySessionId
        must be present for completeness; the session snapshot has no play-session
        identifier to compare against.
        """
        required = ("DeviceId", "UserId", "PlaySessionId", "ItemId", "PositionTicks")
        if any(not isinstance(data.get(key), str) or not data.get(key) for key in required[:-1]):
            return False
        device_id = str(data["DeviceId"])
        position_ticks = data.get("PositionTicks")
        if (
            not isinstance(position_ticks, int)
            or isinstance(position_ticks, bool)
            or position_ticks < 0
        ):
            return False
        if not self.last_update_success:
            return False
        if not self._push_is_healthy() or self.data is None:
            return False
        session = self.data.get(device_id)
        if (
            session is None
            or session.user_id != data["UserId"]
            or session.now_playing is None
            or session.now_playing.item_id != data["ItemId"]
            or session.play_state is None
        ):
            return False
        # Bind the PlaySessionId to the existing item/device bookkeeping record.
        # The Sessions snapshot has no play-session ID, so the first progress frame
        # may establish it; subsequent frames must match that exact record.
        tracking_key = f"{data['UserId']}:{data['PlaySessionId']}"
        known_play = self._playback_sessions.get(tracking_key)
        if known_play is not None:
            if (
                known_play.get("device_id") != device_id
                or known_play.get("item_id") != data["ItemId"]
            ):
                return False
        else:
            device_records = [
                (key, self._playback_sessions.get(key, {}))
                for key in self._device_index.get(device_id, set())
            ]
            matching = [
                (key, record)
                for key, record in device_records
                if record.get("user_id") == data["UserId"]
                and record.get("item_id") == data["ItemId"]
            ]
            # A first progress frame may migrate only a snapshot-created fallback
            # record keyed by this user/device. Never bind an arbitrary new ID to
            # a record already associated with a different play session.
            fallback_key = f"{data['UserId']}:{device_id}"
            if len(matching) != 1 or matching[0][0] != fallback_key:
                return False
        # Apply only the position delta; item metadata remains authoritative.
        updated = replace(
            session,
            play_state=replace(
                session.play_state,
                position_seconds=position_ticks / EMBY_TICKS_PER_SECOND,
            ),
        )
        # Even an equal-position accepted frame establishes a newer progress
        # observation and must protect this device from an in-flight REST result.
        self._progress_revision[device_id] = self._progress_revision.get(device_id, 0) + 1
        if self._reconcile_task is not None and not self._reconcile_task.done():
            self._reconcile_dirty = True
        if updated == session:
            return True
        # A concurrent REST reconciliation must not later replace this newer
        # local position with its older response. Its follow-up refresh captures
        # the post-delta server state.
        sessions = dict(self.data)
        sessions[device_id] = updated
        self._pending_changed_devices = {device_id}
        self._published_sessions = sessions.copy()
        self.async_set_updated_data(sessions)
        self._pending_changed_devices.clear()
        return True

    def _progress_play_id_conflicts(self, data: Mapping[str, object]) -> bool:
        """Return whether an explicit play ID conflicts with known bookkeeping."""
        user_id = data.get("UserId")
        play_id = data.get("PlaySessionId")
        device_id = data.get("DeviceId")
        if not all(isinstance(value, str) and value for value in (user_id, play_id)):
            return False
        known = self._playback_sessions.get(f"{user_id}:{play_id}")
        if known is not None:
            if isinstance(device_id, str) and device_id and known.get("device_id") != device_id:
                return True
            item_id = data.get("ItemId")
            return isinstance(item_id, str) and bool(item_id) and known.get("item_id") != item_id
        if isinstance(device_id, str) and device_id:
            fallback_key = f"{user_id}:{device_id}"
            fallback = self._playback_sessions.get(fallback_key)
            item_id = data.get("ItemId")
            for known_key in self._device_index.get(device_id, set()):
                record = self._playback_sessions.get(known_key, {})
                if record.get("user_id") != user_id or known_key == fallback_key:
                    continue
                # A non-fallback indexed record is already bound to a real play ID;
                # do not allow a different explicit ID to migrate/take over it.
                return True
            if fallback is not None:
                known_item_id = fallback.get("item_id")
                if isinstance(known_item_id, str) and known_item_id:
                    return not isinstance(item_id, str) or not item_id or known_item_id != item_id
        return False

    def _track_playback_progress(self, data: Mapping[str, object]) -> None:
        """Track playback progress for watch time statistics (per user).

        Calculates watch time from position deltas, ignoring backward seeks
        and large forward jumps (which indicate seeks rather than actual playback).

        Args:
            data: PlaybackProgress WebSocket event data or session data with PlayState.
        """
        # Daily rollover is handled on every refresh (_roll_over_if_new_day),
        # not here, so an idle server still resets at local midnight (#355).

        # Extract user ID - required for per-user tracking
        user_id = str(data.get("UserId") or "")
        if not user_id:
            return

        # Extract session ID - use PlaySessionId, DeviceId, or Id as fallback
        session_id = str(data.get("PlaySessionId") or data.get("DeviceId") or data.get("Id") or "")
        if not session_id:
            return

        # Create a unique key combining user and session
        tracking_key = f"{user_id}:{session_id}"

        # Issue #373: a snapshot frame carries no PlaySessionId. Reuse the device's
        # play record for this user rather than creating a second record for the
        # same play. Deterministic: the snapshot-created record for this user+device
        # is only ever the fallback key, so a progress frame that later carries the
        # PlaySessionId migrates it onto the real key (one record per play).
        device_key = str(data.get("DeviceId") or "")
        if not data.get("PlaySessionId"):
            tracking_key = self._play_key_for_device(user_id, device_key, tracking_key)
        elif device_key:
            fallback = f"{user_id}:{device_key}"
            if fallback in self._playback_sessions and fallback != tracking_key:
                self._migrate_playback_record(fallback, tracking_key)

        # Handle both direct PositionTicks and nested PlayState.PositionTicks
        position_ticks = data.get("PositionTicks")
        if position_ticks is None:
            play_state = data.get("PlayState", {})
            if isinstance(play_state, dict):
                position_ticks = play_state.get("PositionTicks")

        if not isinstance(position_ticks, int) or position_ticks is None:
            position_ticks = 0

        # Get item info from either direct fields or nested NowPlayingItem
        now_playing = data.get("NowPlayingItem", {})
        if not isinstance(now_playing, dict):
            now_playing = {}
        item_id = str(data.get("ItemId") or now_playing.get("Id", ""))
        item_name = str(data.get("ItemName") or now_playing.get("Name", ""))
        user_name = str(data.get("UserName") or "")

        # Skip if paused (from PlayState): keep the record fresh, count nothing.
        play_state = data.get("PlayState", {})
        paused = isinstance(play_state, dict) and bool(play_state.get("IsPaused"))

        # Calculate watch time since last update (only for existing sessions)
        existing = self._playback_sessions.get(tracking_key)
        if not paused and existing is not None:
            last_position = existing.get("position_ticks", 0)
            if isinstance(last_position, int) and position_ticks > last_position:
                # Only count forward progress. Keep the exact fractional delta so
                # repeated sub-second intervals sum correctly (#355).
                seconds_delta = (position_ticks - last_position) / EMBY_TICKS_PER_SECOND
                # A jump longer than the threshold is a seek, not playback: count
                # nothing. The baseline still advances below so progress resumes
                # from the new position.
                if seconds_delta <= MAX_PLAYBACK_DELTA_SECONDS:
                    current_user_time = self._user_watch_times.get(user_id, 0.0)
                    self._user_watch_times[user_id] = current_user_time + seconds_delta
                    _LOGGER.debug(
                        "Watch time added for user %s: %.3f seconds (user total: %d)",
                        user_name or user_id,
                        seconds_delta,
                        int(self._user_watch_times[user_id]),
                    )

        # Issue #373: one record per (user, play session), indexed by its device
        # so SessionEnded retires it by exact key. Freshness is monotonic.
        device_key = str(data.get("DeviceId") or "")
        self._playback_sessions[tracking_key] = {
            "position_ticks": position_ticks,
            "last_seen": self._monotonic(),
            "device_id": device_key,
            "item_id": item_id,
            "item_name": item_name,
            "user_id": user_id,
            "user_name": user_name,
        }
        if device_key:
            self._device_index.setdefault(device_key, set()).add(tracking_key)

    def _play_key_for_device(self, user_id: str, device_key: str, default: str) -> str:
        """Return the one tracking key for this user's play on a device (Issue #373).

        Args:
            user_id: The user the frame belongs to.
            device_key: The frame's DeviceId, or "" when absent.
            default: Key to use when the device has no play record for this user.

        Returns:
            The existing record key for this user+device, or ``default``.
        """
        if not device_key:
            return default
        for known in sorted(self._device_index.get(device_key, ())):
            if known.startswith(f"{user_id}:"):
                return known
        return default

    def _migrate_playback_record(self, old_key: str, new_key: str) -> None:
        """Move a snapshot-created record onto its PlaySessionId key (Issue #373).

        Args:
            old_key: The device-keyed record created by a snapshot frame.
            new_key: The "{user_id}:{PlaySessionId}" key for the same play.
        """
        record = self._playback_sessions.pop(old_key, None)
        if record is None:
            return
        device_key = str(record.get("device_id") or "")
        keys = self._device_index.get(device_key)
        if keys is not None:
            keys.discard(old_key)
        self._playback_sessions[new_key] = record

    def _remove_playback_record(self, tracking_key: str) -> bool:
        """Remove one record and its device-index entry. Returns True if it existed.

        Args:
            tracking_key: The "{user_id}:{play_session_id}" record key.
        """
        record = self._playback_sessions.pop(tracking_key, None)
        if record is None:
            return False
        device_key = str(record.get("device_id") or "")
        keys = self._device_index.get(device_key)
        if keys is not None:
            keys.discard(tracking_key)
            if not keys:
                del self._device_index[device_key]
        return True

    def _cleanup_playback_session(self, data: Mapping[str, object]) -> None:
        """Remove playback session tracking when playback stops.

        Args:
            data: PlaybackStopped WebSocket event data.
        """
        user_id = str(data.get("UserId", ""))
        device_id = str(data.get("DeviceId", ""))
        play_session_id = str(data.get("PlaySessionId", "")) or device_id
        tracking_key = f"{user_id}:{play_session_id}"
        if self._remove_playback_record(tracking_key):
            _LOGGER.debug("Cleaned up playback session: %s", tracking_key)
        if data.get("PlaySessionId"):
            self._release_audio_session(str(data["PlaySessionId"]))

        # Invalidate discovery cache for this user (playback affected their discovery data)
        if user_id:
            self._invalidate_discovery_cache_for_user(user_id)

    def _release_audio_session(self, play_session_id: str) -> None:
        """Retire this entry's audio session record once its playback completed (#422).

        The media source is created lazily, so a missing value means no audio was
        resolved and nothing is tracked.

        Args:
            play_session_id: The PlaySessionId of the stopped playback.
        """
        from .media_source import DATA_EMBY_MEDIA_SOURCE, EmbyMediaSource

        hass_data: Mapping[object, object] = getattr(self.hass, "data", None) or {}
        source: object = hass_data.get(DATA_EMBY_MEDIA_SOURCE)
        if isinstance(source, EmbyMediaSource):
            source.release_session(self.config_entry.entry_id, play_session_id)

    def _cleanup_session_tracking(self, data: Mapping[str, object]) -> None:
        """Remove all tracking for a device whose session ended (exact DeviceId).

        Issue #373: a keyed lookup through the device index, not a substring scan.

        Args:
            data: SessionEnded WebSocket event data.
        """
        device_id = str(data.get("DeviceId") or "")
        if not device_id:
            return

        for key in list(self._device_index.get(device_id, ())):
            self._remove_playback_record(key)
            _LOGGER.debug("Cleaned up session tracking for device: %s", key)

    def _cleanup_stale_sessions(
        self,
        max_age_seconds: float = STALE_PLAYBACK_WINDOW_SECONDS,
        active_device_ids: frozenset[str] = frozenset(),
    ) -> None:
        """Reap records not refreshed within the monotonic window (Issue #373).

        A record is reaped when its monotonic age exceeds the window. Records
        are retained while refreshed by progress or by an authoritative snapshot.

        Args:
            max_age_seconds: Monotonic window in seconds.
        """
        now = self._monotonic()
        stale = [
            key
            for key, record in self._playback_sessions.items()
            if _is_stale(record, now, max_age_seconds)
            and str(record.get("device_id") or "") not in active_device_ids
        ]
        for key in stale:
            self._remove_playback_record(key)
            _LOGGER.debug("Cleaned up stale playback session: %s", key)

    def _reconcile_playback_with_snapshot(self, active_device_ids: set[str]) -> None:
        """Retire records the authoritative snapshot no longer lists as playing.

        Issue #373: a record survives only while its device is still listed with
        active or paused playback. Missed stop frames and disconnected devices are
        reaped here, so retained state is bounded by the live snapshot.

        Args:
            active_device_ids: Device IDs whose snapshot entry has NowPlayingItem.
        """
        for device_id in list(self._device_index):
            if device_id not in active_device_ids:
                for key in list(self._device_index.get(device_id, ())):
                    self._remove_playback_record(key)
                    _LOGGER.debug("Snapshot no longer lists playback: %s", key)
        # Blocker 1: a device the snapshot still lists as playing is never stale-reaped.
        self._cleanup_stale_sessions(active_device_ids=frozenset(active_device_ids))

    def _invalidate_discovery_cache_for_user(self, user_id: str) -> None:
        """Invalidate discovery cache for a specific user.

        Called when user-specific events occur (PlaybackStopped, UserDataChanged).

        Args:
            user_id: The user ID whose cache should be invalidated.
        """
        runtime_data = getattr(self.config_entry, "runtime_data", None)
        if runtime_data is None:
            return

        discovery_coordinators = getattr(runtime_data, "discovery_coordinators", None)
        if not discovery_coordinators:
            return

        coordinator = discovery_coordinators.get(user_id)
        if coordinator is not None:
            coordinator.invalidate_cache_for_user(user_id)
            _LOGGER.debug(
                "Invalidated discovery cache for user %s on %s",
                user_id,
                self.server_name,
            )

    def _invalidate_all_discovery_caches(self) -> None:
        """Invalidate discovery cache for all users.

        Called when global events occur (LibraryChanged) that affect all users.
        """
        runtime_data = getattr(self.config_entry, "runtime_data", None)
        if runtime_data is None:
            return

        discovery_coordinators = getattr(runtime_data, "discovery_coordinators", None)
        if not discovery_coordinators:
            return

        for coordinator in discovery_coordinators.values():
            coordinator.on_library_changed()

        _LOGGER.debug(
            "Invalidated discovery cache for all users (%d) on %s",
            len(discovery_coordinators),
            self.server_name,
        )

    async def _async_update_data(self) -> dict[str, EmbySession]:
        """Fetch session data from Emby server with graceful degradation.

        Returns:
            Dictionary mapping device_id to EmbySession.

        Raises:
            UpdateFailed: If fetching data fails and no cached data available.
        """
        started_at = time.perf_counter()
        sessions_revision = self._sessions_revision
        progress_revision = getattr(self, "_progress_revision", {}).copy()
        try:
            sessions_data: list[EmbySessionResponse] = await self.client.async_get_sessions()
            self._metrics.record_coordinator_update(
                "sessions", (time.perf_counter() - started_at) * 1000, success=True
            )
            # Success - reset failure counter
            self._consecutive_failures = 0
            # #375: any successful contact ends the outage (re-arms its one log).
            self._outage_logged = False
        except EmbyConnectionError as err:
            self._metrics.record_coordinator_update(
                "sessions", (time.perf_counter() - started_at) * 1000, success=False
            )
            self._consecutive_failures += 1
            # Check if recovery is needed
            if self._consecutive_failures >= self._max_consecutive_failures:
                await self._attempt_recovery()
            # #404: an outage is a failed update. Returning the cached snapshot
            # would keep last_update_success True and show stale state as success.
            # The DataUpdateCoordinator keeps the previous data for diagnostics.
            if self.data is not None:
                _LOGGER.warning(
                    "Failed to fetch sessions; entities unavailable: %s",
                    err,
                )
            raise UpdateFailed(f"Failed to connect to Emby server: {err}") from err
        except EmbyError as err:
            self._metrics.record_coordinator_update(
                "sessions", (time.perf_counter() - started_at) * 1000, success=False
            )
            self._consecutive_failures += 1
            raise UpdateFailed(f"Error fetching sessions: {err}") from err

        # A valid full push is newer than a request that was already outstanding.
        # Discard the reply before touching telemetry, playback records or events.
        # In particular, an empty push is authoritative and a lost connection
        # does not make a previously superseded reply current again.
        if self._sessions_revision != sessions_revision or self._shutdown_requested:
            return self.data if self.data is not None else {}

        # Parse sessions and index by device_id
        sessions: dict[str, EmbySession] = {}
        telemetry_sessions: dict[str, EmbySession] = {}
        telemetry_keys: set[str] = set()
        active_devices = _active_device_ids(sessions_data)
        ignore_web = self.ignore_web_players
        for session_data in sessions_data:
            try:
                session = parse_session(session_data)
                telemetry_sessions[_telemetry_session_key(session, telemetry_keys)] = session
                # Filter to only sessions that support remote control
                # These are the ones we can create media players for
                if not session.supports_remote_control:
                    continue
                # Filter out devices listed in the Ignored devices option (#329)
                if self._is_ignored_device(session):
                    _LOGGER.debug("Ignoring device from options: %s", session.device_name)
                    continue
                # Filter out web browser players if option is enabled
                if ignore_web and self._is_web_player(session):
                    _LOGGER.debug(
                        "Ignoring web browser session: %s (%s)",
                        session.device_name,
                        session.client_name,
                    )
                    continue
                sessions[session.device_id] = session
            except (KeyError, ValueError) as err:
                _LOGGER.warning(
                    "Failed to parse session data: %s - %s",
                    err,
                    session_data.get("DeviceName", "Unknown"),
                )
                continue

        # Polls skip malformed rows to preserve the established partial-refresh behavior.
        # WebSocket frames remain atomic in _process_sessions_data.
        # Preserve any progress delta received while this REST request was in
        # flight. This applies to polling, explicit refreshes and reconciliation.
        if self.data is not None:
            changed_devices = {
                device_id
                for device_id, revision in getattr(self, "_progress_revision", {}).items()
                if revision > progress_revision.get(device_id, 0)
            }
            for device_id in changed_devices:
                current = self.data.get(device_id)
                if current is None:
                    continue
                candidate = sessions.get(device_id)
                if (
                    candidate is not None
                    and current.user_id == candidate.user_id
                    and current.now_playing is not None
                    and candidate.now_playing is not None
                    and current.now_playing.item_id == candidate.now_playing.item_id
                    and current.play_state is not None
                    and candidate.play_state is not None
                ):
                    sessions[device_id] = replace(
                        candidate,
                        play_state=replace(
                            candidate.play_state,
                            position_seconds=current.play_state.position_seconds,
                        ),
                    )

        # Issue #373: the authoritative REST snapshot retires unlisted records too.
        self._reconcile_playback_with_snapshot(active_devices)
        self._transcoding_sessions = telemetry_sessions

        # #355: roll over at local midnight on every refresh, not only on playback.
        self._roll_over_if_new_day()

        # Fire events for session and playback changes (Issue #285)
        # This ensures events fire on both polling and WebSocket paths
        self._fire_session_change_events(sessions)

        # Preserve the failed-to-healthy transition before HA marks the poll successful.
        self._notify_recovery = not self.last_update_success
        self._clear_stopped_positions(sessions)
        # Issue #363: preserve the published mapping when no entity-visible change exists.
        # Notify global listeners for telemetry-only changes without data replacement.
        previous = self.data
        if previous is not None and not self._has_entity_change(previous, sessions):
            if self._telemetry_changed():
                self._published_transcoding_sessions = self._transcoding_sessions.copy()
                self._published_sessions = sessions.copy()
                self._pending_changed_devices = set()
                self.async_update_listeners()
                self._pending_changed_devices.clear()
                return sessions
            return previous

        self._published_transcoding_sessions = self._transcoding_sessions.copy()
        return sessions

    async def _attempt_recovery(self) -> None:
        """Attempt to recover from repeated failures.

        Verify the REST endpoint separately from the WebSocket supervisor.
        """
        _LOGGER.info(
            "Attempting automatic recovery after %d failures",
            self._consecutive_failures,
        )

        # Refresh server info to verify connectivity
        try:
            await self.client.async_get_server_info()
            _LOGGER.info("Recovery successful, server is responding")
        except EmbyError:
            _LOGGER.warning("Recovery failed, server still unreachable")

    def get_image_url(
        self,
        item_id: str,
        image_type: str = "Primary",
        max_width: int | None = None,
        max_height: int | None = None,
        tag: str | None = None,
    ) -> str:
        """Return a HA-signed proxy path for an item image (no server key).

        Args:
            item_id: The item ID.
            image_type: Image type (Primary, Backdrop, Thumb, etc.).
            max_width: Optional maximum width.
            max_height: Optional maximum height.
            tag: Optional image tag for cache busting.

        Returns:
            Signed relative path to the HA image proxy.
        """
        params: dict[str, str] = {}
        if tag is not None:
            params["tag"] = tag
        if max_width is not None:
            params["maxWidth"] = str(max_width)
        if max_height is not None:
            params["maxHeight"] = str(max_height)
        return async_sign_image_path(self.hass, self.server_id, item_id, image_type, params)

    def get_stream_url(
        self,
        kind: str,
        item_id: str,
        params: dict[str, str],
    ) -> str:
        """Return a HA-signed proxy path for an item stream (no server key).

        Args:
            kind: Stream kind ("video" or "audio").
            item_id: The item ID.
            params: Stream query parameters to forward (allowlisted).

        Returns:
            Signed relative path to the HA stream proxy.
        """
        return async_sign_stream_path(self.hass, self.server_id, kind, item_id, params)

    def get_session(self, device_id: str) -> EmbySession | None:
        """Get a specific session by device ID.

        Args:
            device_id: The device ID to look up.

        Returns:
            The session if found, None otherwise.
        """
        if self.data is None:
            return None
        result: EmbySession | None = self.data.get(device_id)
        return result

    async def async_setup_websocket(
        self,
        session: aiohttp.ClientSession,
    ) -> None:
        """Set up WebSocket connection for real-time updates.

        Args:
            session: aiohttp ClientSession for WebSocket connection.
        """
        websocket = self._websocket = EmbyWebSocket(
            host=self.client.host,
            port=self.client.port,
            api_key=self.client.api_key,
            ssl=self.client.ssl,
            device_id=f"ha-emby-{self.server_id}",
            session=session,
            metrics=self.client.metrics,
        )

        websocket.set_message_callback(self._handle_websocket_message)
        await self._async_connect_websocket(websocket)
        # A single background task owns all retries, subscriptions and receives.
        self._websocket_receive_task = self.config_entry.async_create_background_task(
            self.hass,
            self._async_websocket_receive_loop(),
            name="embymedia_websocket_receive",
        )

    async def _async_connect_websocket(self, websocket: EmbyWebSocket) -> None:
        """Publish WebSocket availability only after the subscription succeeds."""
        try:
            await websocket.async_connect()
            interval_ms = self.config_entry.options.get(
                CONF_WEBSOCKET_INTERVAL, DEFAULT_WEBSOCKET_INTERVAL
            )
            async with asyncio.timeout(WS_CONNECT_TIMEOUT):
                await websocket.async_subscribe_sessions(interval_ms=interval_ms)
        except asyncio.CancelledError:
            await self._async_close_websocket(websocket)
            raise
        except Exception as err:
            _LOGGER.warning(
                "Failed to connect WebSocket or subscribe to sessions for %s: %s",
                self.server_name,
                type(err).__name__,
            )
            await self._async_close_websocket(websocket)
        else:
            self._notify_websocket_connection(True)

    def _notify_websocket_connection(self, connected: bool) -> None:
        """Keep notification failures from interrupting receive or socket cleanup."""
        try:
            self._handle_websocket_connection(connected)
        except Exception as err:
            _LOGGER.warning("WebSocket connection notification failed: %s", type(err).__name__)

    async def _async_close_websocket(self, websocket: EmbyWebSocket) -> None:
        """Attempt to close the socket without interrupting recovery."""
        try:
            await websocket.async_disconnect()
        except Exception as err:
            _LOGGER.warning("WebSocket close failed: %s", type(err).__name__)

    async def _async_websocket_receive_loop(self) -> None:
        """Receive updates and recover from EOF or failed attempts with capped backoff."""
        websocket = self._websocket
        if websocket is None:
            return
        delay = DEFAULT_RECONNECT_INTERVAL
        while True:
            if self._websocket_enabled:
                try:
                    await websocket.async_run_receive_loop()
                except Exception as err:
                    _LOGGER.warning("WebSocket receive failed; will retry: %s", type(err).__name__)
                finally:
                    # A flapping connection can deliver one snapshot before every
                    # disconnect. Only a stable Sessions streak resets backoff.
                    if self._ws_consecutive_success >= WEBSOCKET_STABLE_THRESHOLD:
                        delay = DEFAULT_RECONNECT_INTERVAL
                    self._notify_websocket_connection(False)
                await self._async_close_websocket(websocket)
            await asyncio.sleep(delay)
            delay = min(delay * 2, DEFAULT_MAX_RECONNECT_INTERVAL)
            await self._async_connect_websocket(websocket)

    async def async_shutdown_websocket(self) -> None:
        """Shut down WebSocket connection and release playback bookkeeping."""
        self._sessions_revision += 1
        self._cancel_reconciliation()
        # Issue #373: unload releases every remaining record and its index entry.
        self._playback_sessions.clear()
        self._device_index.clear()
        # Cancel the receive loop task first
        if self._websocket_receive_task is not None:
            self._websocket_receive_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._websocket_receive_task
            self._websocket_receive_task = None

        if self._websocket is not None:
            await self._websocket.async_stop_reconnect_loop()
            self._websocket = None
            _LOGGER.info("WebSocket disconnected from Emby server %s", self.server_name)
        self._websocket_enabled = False
        self._last_sessions_push = None
        self._on_websocket_error()

    def _handle_websocket_message(
        self,
        message_type: str,
        data: object,
    ) -> None:
        """Handle incoming WebSocket messages.

        Args:
            message_type: The type of message received.
            data: The message payload.
        """
        # Issue #395: a non-object Data payload is logged and skipped so the
        # receive loop stays connected. Sessions carries a list; the rest carry an object.
        if message_type == "Sessions":
            if not isinstance(data, list):
                _LOGGER.debug("Ignoring non-list Sessions payload on %s", self.server_name)
            elif self._process_sessions_data(data):
                if self._websocket_enabled:
                    if not self._push_is_healthy():
                        # Do not carry a streak over a gap between fresh snapshots.
                        self._on_websocket_error()
                    self._last_sessions_push = self._monotonic()
                    self._on_websocket_message_success()
                    if self._polling_disabled and self._push_expiry_unsub is None:
                        self._push_expiry_unsub = async_call_later(
                            self.hass, self._push_freshness_seconds(), self._check_push_expiry
                        )
                return
            self._on_websocket_error()
            return

        if message_type in _OBJECT_DATA_MESSAGE_TYPES and not isinstance(data, dict):
            _LOGGER.debug("Ignoring non-object %s payload on %s", message_type, self.server_name)
            return

        if message_type == "PlaybackProgress" and isinstance(data, dict):
            # Apply exposed progress only when the complete frame identifies the
            # exact current session and item; partial frames remain bookkeeping-only.
            self._apply_complete_progress_delta(data)
            # Bookkeeping remains independent of publication eligibility, except
            # explicit foreign/conflicting play IDs must never migrate a record.
            if not self._progress_play_id_conflicts(data):
                self._track_playback_progress(data)
            # Issue #365: a healthy push already carries session state, so only
            # reconcile over REST when the pushed snapshot is absent or stale.
            # Stale progress still goes through the 2 s debounce so a slow pusher
            # cannot drive one REST fetch per frame.
            if not self._push_is_healthy():
                self._trigger_debounced_reconciliation()
        elif message_type == "PlaybackStarted":
            # Trigger a refresh to get latest session state (with debouncing)
            self._trigger_debounced_refresh()
        elif message_type == "PlaybackStopped" and isinstance(data, dict):
            # Clean up playback session tracking when playback stops
            self._cleanup_playback_session(data)
            self._trigger_debounced_refresh()
        elif message_type == "SessionEnded" and isinstance(data, dict):
            # Clean up all tracking for a session that ended
            self._cleanup_session_tracking(data)
            self._trigger_debounced_refresh()
        elif message_type == "ServerRestarting":
            _LOGGER.info("Emby server %s is restarting", self.server_name)
        elif message_type == "ServerShuttingDown":
            _LOGGER.warning("Emby server %s is shutting down", self.server_name)
        # Phase 21: Library and user data events
        elif message_type == "LibraryChanged":
            self._handle_library_changed(data)
        elif message_type == "UserDataChanged":
            self._handle_user_data_changed(data)
        elif message_type == "NotificationAdded":
            self._handle_notification_added(data)
        elif message_type in ("UserUpdated", "UserDeleted"):
            self._handle_user_changed(message_type, data)
        else:
            _LOGGER.debug("Unhandled WebSocket message type: %s", message_type)

    def _trigger_debounced_refresh(self) -> None:
        """Trigger a refresh with debouncing to prevent excessive API calls."""
        now = self._monotonic()
        if (
            self._last_websocket_refresh is None
            or now - self._last_websocket_refresh > WEBSOCKET_REFRESH_DEBOUNCE.total_seconds()
        ):
            self._last_websocket_refresh = now
            self._trigger_reconciliation()

    def _trigger_debounced_reconciliation(self) -> None:
        """Debounce progress-driven reconciliation at the 2 s window (Issue #365).

        A frame inside the window is not dropped: one trailing timer fires at the
        window end so the final state is still reconciled.
        """
        now = self._monotonic()
        window = WEBSOCKET_REFRESH_DEBOUNCE.total_seconds()
        if self._last_websocket_refresh is None or now - self._last_websocket_refresh > window:
            self._last_websocket_refresh = now
            self._trigger_reconciliation()
            return
        if self._debounce_unsub is None:
            delay = window - (now - self._last_websocket_refresh)
            self._debounce_unsub = async_call_later(self.hass, delay, self._fire_debounced)

    @callback
    def _fire_debounced(self, _now: datetime) -> None:
        """Run the trailing reconciliation scheduled by a debounced progress frame."""
        self._debounce_unsub = None
        self._last_websocket_refresh = self._monotonic()
        self._trigger_reconciliation()

    def _push_is_healthy(self) -> bool:
        """Return True when a connected WebSocket delivered a fresh Sessions snapshot.

        Issue #365: progress frames skip REST only in this state. The snapshot is
        fresh while its monotonic age is within the freshness window, which is
        the larger of the floor and a multiple of the configured subscription
        interval. A negative age (stamp ahead of the clock) is treated as stale.
        """
        if not self._websocket_enabled or self._last_sessions_push is None:
            return False
        age = self._monotonic() - self._last_sessions_push
        if age < 0:
            return False
        return age <= self._push_freshness_seconds()

    def _push_freshness_seconds(self) -> float:
        """Return the freshness window derived from the configured subscription interval."""
        interval_ms = self.config_entry.options.get(
            CONF_WEBSOCKET_INTERVAL, DEFAULT_WEBSOCKET_INTERVAL
        )
        interval_seconds = float(interval_ms) / 1000
        return max(
            float(WEBSOCKET_PUSH_FRESHNESS_FLOOR),
            WEBSOCKET_PUSH_FRESHNESS_FACTOR * interval_seconds,
        )

    def _trigger_reconciliation(self) -> None:
        """Request a REST reconciliation through the single in-flight gate.

        If a refresh is already running, mark the gate dirty so exactly one
        trailing refresh runs after it. Repeated triggers while dirty coalesce.
        """
        if self._reconcile_task is not None and not self._reconcile_task.done():
            self._reconcile_dirty = True
            return
        self._reconcile_dirty = False
        self._reconcile_task = self.hass.async_create_task(self._run_reconciliation())

    async def _run_reconciliation(self) -> None:
        """Run one refresh, then at most one trailing refresh if marked dirty."""
        try:
            while True:
                self._reconcile_dirty = False
                await self.async_refresh()
                if not self._reconcile_dirty:
                    return
        finally:
            self._reconcile_dirty = False
            self._reconcile_task = None

    def _cancel_reconciliation(self) -> None:
        """Cancel in-flight reconciliation, pending debounce timer and trailing refresh."""
        self._reconcile_dirty = False
        if self._debounce_unsub is not None:
            self._debounce_unsub()
            self._debounce_unsub = None
        if self._reconcile_task is not None:
            self._reconcile_task.cancel()
            self._reconcile_task = None
        # Issue #364: cancel the pending library flush and clear its dirty state.
        self._library_dirty_all = False
        if self._library_flush_unsub is not None:
            self._library_flush_unsub()
            self._library_flush_unsub = None
        if self._library_refresh_task is not None:
            self._library_refresh_task.cancel()
            self._library_refresh_task = None

    def _handle_websocket_connection(self, connected: bool) -> None:
        """Handle WebSocket connection state changes.

        Args:
            connected: True if connected, False if disconnected.
        """
        self._websocket_enabled = connected
        if connected:
            # #375: a live WebSocket is successful contact; re-arm the outage log.
            self._outage_logged = False
            _LOGGER.info("WebSocket connected and subscribed to sessions on %s", self.server_name)
        else:
            _LOGGER.warning("WebSocket disconnected from Emby server. Using polling fallback")
            # Reset WebSocket stability tracking (Issue #287)
            self._last_sessions_push = None
            self._ws_consecutive_success = 0
            self._enable_polling()

        # Notify library coordinator of WebSocket status change (#289)
        # When WebSocket is active, LibraryChanged events trigger immediate refreshes,
        # so library polling can be extended from 1 hour to 6 hours
        self._update_library_coordinator_websocket_status(connected)

    def _update_library_coordinator_websocket_status(self, connected: bool) -> None:
        """Update library coordinator's WebSocket status.

        When WebSocket is active, the library coordinator can extend its
        polling interval since LibraryChanged events will trigger immediate
        refreshes. When disconnected, it falls back to normal polling.

        Args:
            connected: True if WebSocket is connected.
        """
        runtime_data = getattr(self.config_entry, "runtime_data", None)
        if runtime_data is not None and hasattr(runtime_data, "library_coordinator"):
            library_coordinator = runtime_data.library_coordinator
            if hasattr(library_coordinator, "set_websocket_active"):
                library_coordinator.set_websocket_active(active=connected)

    def _process_sessions_data(
        self,
        sessions_data: list[EmbySessionResponse],
    ) -> bool:
        """Process an atomic Sessions snapshot; report whether it was valid.

        Args:
            sessions_data: List of session data dictionaries from the API.
        """
        sessions: dict[str, EmbySession] = {}
        telemetry_sessions: dict[str, EmbySession] = {}
        telemetry_keys: set[str] = set()
        parse_failed = False
        playback_frames: list[EmbySessionResponse] = []

        for session_data in sessions_data:
            try:
                if not isinstance(session_data, dict) or not all(
                    isinstance(session_data.get(field), str) and session_data.get(field)
                    for field in ("Id", "DeviceId", "DeviceName", "Client")
                ):
                    raise ValueError("Invalid session identity")
                session = parse_session(session_data)
                telemetry_sessions[_telemetry_session_key(session, telemetry_keys)] = session
                # Ignored devices produce no sessions, playback tracking or events (#329).
                if self._is_ignored_device(session):
                    continue
                if session.supports_remote_control:
                    sessions[session.device_id] = session

                # Track playback progress for sessions with active playback (Phase 18)
                if session_data.get("NowPlayingItem"):
                    playback_frames.append(session_data)
            except (AttributeError, KeyError, TypeError, ValueError) as err:
                parse_failed = True
                _LOGGER.warning(
                    "Failed to parse session data from WebSocket: %s - %s",
                    err,
                    session_data.get("DeviceName", "Unknown")
                    if isinstance(session_data, dict)
                    else "Unknown",
                )
                continue

        if parse_failed:
            return False

        # Count every accepted snapshot, even an empty or unchanged one.
        self._sessions_revision += 1
        for session_data in playback_frames:
            self._track_playback_progress(session_data)
        self._transcoding_sessions = telemetry_sessions

        # Issue #373: the authoritative snapshot retires records it no longer lists.
        self._reconcile_playback_with_snapshot(_active_device_ids(sessions_data))

        # #355: roll over at local midnight on every refresh, not only on playback.
        self._roll_over_if_new_day()

        # Fire events for session and playback changes using shared logic
        self._fire_session_change_events(sessions)

        # Issue #363: identical healthy frames must not fan out to listeners.
        previous_sessions = self._published_sessions
        entity_visible_changed = self._has_entity_change(previous_sessions, sessions)
        telemetry_changed = self._telemetry_changed()
        if not entity_visible_changed:
            if not telemetry_changed:
                return True
            self._published_transcoding_sessions = self._transcoding_sessions.copy()
            self._published_sessions = sessions.copy()
            self.data = sessions
            self._pending_changed_devices = set()
            self._notify_global_listeners()
            self._pending_changed_devices.clear()
            return True

        self._published_transcoding_sessions = self._transcoding_sessions.copy()
        new_devices = set(sessions) - set(previous_sessions or {})
        self._clear_stopped_positions(sessions)
        self._notify_recovery = not self.last_update_success
        self._pending_changed_devices = self._changed_device_ids(previous_sessions, sessions)
        self._published_sessions = sessions.copy()
        self.async_set_updated_data(sessions)
        self._notify_recovery = False
        self._pending_changed_devices.clear()
        if new_devices:
            self._notify_device_discovery()
        return True

    def _notify_device_discovery(self) -> None:
        """Notify discovery callbacks after a new device appears."""
        for update_callback, context in tuple(self._listeners.values()):
            if context == SESSION_DISCOVERY_CONTEXT:
                update_callback()

    def _notify_global_listeners(self) -> None:
        """Notify only global listeners for telemetry-only updates."""
        for update_callback, context in tuple(self._listeners.values()):
            if context is None:
                update_callback()

    def async_update_listeners(self) -> None:
        """Notify changed device listeners while preserving global listeners."""
        changed_devices = self._pending_changed_devices or self._changed_device_ids(
            self._published_sessions, self.data or {}
        )
        for update_callback, context in tuple(self._listeners.values()):
            if (
                context is None
                or self._notify_recovery
                or (isinstance(context, frozenset) and bool(context & changed_devices))
            ) and context != SESSION_DISCOVERY_CONTEXT:
                update_callback()
        if self.data is not None and not self._pending_changed_devices:
            new_devices = set(self.data) - set(self._published_sessions or {})
            self._published_sessions = self.data.copy()
            if new_devices:
                self._notify_device_discovery()
        self._notify_recovery = False

    def _changed_device_ids(
        self,
        previous: dict[str, EmbySession] | None,
        sessions: dict[str, EmbySession],
    ) -> set[str]:
        """Return device IDs with changed exposed session data."""
        if previous is None or not self.last_update_success:
            return set(sessions) | set(previous or {})
        return {
            device_id
            for device_id in previous.keys() | sessions.keys()
            if (
                previous.get(device_id) is None
                or sessions.get(device_id) is None
                or replace(previous[device_id], last_activity=None)
                != replace(sessions[device_id], last_activity=None)
            )
        }

    def _clear_stopped_positions(self, sessions: dict[str, EmbySession]) -> None:
        """Discard timestamps for stopped or removed sessions."""
        for device_id in tuple(self._position_updated_at):
            session = sessions.get(device_id)
            if session is None or session.play_state is None:
                del self._position_updated_at[device_id]

    def position_updated_at(self, device_id: str, position_seconds: float) -> datetime:
        """Return a stable timestamp for the current playback identity and state."""
        session = (self.data or {}).get(device_id)
        identity = (
            position_seconds,
            session.session_id if session is not None else "",
            session.now_playing.item_id if session and session.now_playing else None,
            session.play_state.is_paused if session and session.play_state else False,
        )
        cached = self._position_updated_at.get(device_id)
        if cached is not None and cached[0] == identity:
            return cached[1]
        updated_at: datetime = dt_util.utcnow()
        self._position_updated_at[device_id] = (identity, updated_at)
        return updated_at

    def _has_entity_change(
        self,
        previous: dict[str, EmbySession] | None,
        sessions: dict[str, EmbySession],
    ) -> bool:
        """Return whether a session entity field changed."""
        if previous is None or not self.last_update_success:
            return True
        if previous.keys() != sessions.keys():
            return True
        return any(
            replace(
                previous[device_id],
                last_activity=None,
                transcoding_class="unknown",
                has_transcoding_info=False,
            )
            != replace(
                session,
                last_activity=None,
                transcoding_class="unknown",
                has_transcoding_info=False,
            )
            for device_id, session in sessions.items()
        )

    def _telemetry_changed(self) -> bool:
        """Return whether telemetry differs from the last published snapshot."""
        return self._transcoding_signature(
            self._transcoding_sessions
        ) != self._transcoding_signature(self._published_transcoding_sessions)

    @staticmethod
    def _transcoding_signature(
        sessions: dict[str, EmbySession],
    ) -> dict[str, tuple[bool, str]]:
        """Return telemetry fields that affect transcoding counts."""
        return {
            session_id: (session.has_transcoding_info, session.transcoding_class)
            for session_id, session in sessions.items()
        }

    def _has_publishable_change(
        self,
        previous: dict[str, EmbySession] | None,
        sessions: dict[str, EmbySession],
    ) -> bool:
        """Return True when new sessions differ from the last published state.

        A publication is required for: no previous data (first snapshot), a
        coordinator recovering from a failed update (offline-to-healthy), a
        changed device set, or any change to a session field. ``last_activity``
        is excluded because no entity exposes it and it changes on every frame.

        Args:
            previous: Last published sessions, or None before the first snapshot.
            sessions: Newly parsed sessions keyed by device_id.

        Returns:
            True if listeners must be notified.
        """
        return self._has_entity_change(previous, sessions) or self._telemetry_changed()

    def _fire_session_change_events(
        self,
        sessions: dict[str, EmbySession],
    ) -> None:
        """Fire events for session and playback state changes.

        This method detects and fires events for:
        - Session connected/disconnected
        - Playback started/stopped
        - Media changed
        - Playback paused/resumed

        Called from both polling (_async_update_data) and WebSocket
        (_process_sessions_data) paths to ensure events fire reliably.
        Fixes Issue #285.

        Args:
            sessions: Current sessions dictionary keyed by device_id.
        """
        old_sessions = self.data or {}
        current_devices = set(sessions.keys())
        added = current_devices - self._previous_sessions
        removed = self._previous_sessions - current_devices

        # Fire session connected events for new sessions
        for device_id in added:
            session = sessions[device_id]
            _LOGGER.debug(
                "New session detected: %s (%s)",
                session.device_name,
                session.client_name,
            )
            self._fire_event(device_id, "session_connected")

        # Fire session disconnected events for removed sessions
        for device_id in removed:
            _LOGGER.debug("Session removed: %s", device_id)
            self._fire_event(device_id, "session_disconnected")

        # Check for playback state changes in existing sessions
        for device_id, session in sessions.items():
            old_session = old_sessions.get(device_id)
            if old_session is None:
                # New session - check if it came in already playing
                if session.now_playing is not None:
                    self._fire_event(
                        device_id,
                        "playback_started",
                        {
                            "media_content_id": session.now_playing.item_id,
                            "media_content_type": session.now_playing.media_type.value
                            if session.now_playing.media_type
                            else None,
                            "media_title": session.now_playing.name,
                        },
                    )
                continue

            # Check playback started/stopped
            old_playing = old_session.now_playing
            new_playing = session.now_playing

            if old_playing is None and new_playing is not None:
                # Playback started
                self._fire_event(
                    device_id,
                    "playback_started",
                    {
                        "media_content_id": new_playing.item_id,
                        "media_content_type": new_playing.media_type.value
                        if new_playing.media_type
                        else None,
                        "media_title": new_playing.name,
                    },
                )
            elif old_playing is not None and new_playing is None:
                # Playback stopped
                self._fire_event(device_id, "playback_stopped")
            elif old_playing is not None and new_playing is not None:
                # Check for media change
                if old_playing.item_id != new_playing.item_id:
                    self._fire_event(
                        device_id,
                        "media_changed",
                        {
                            "media_content_id": new_playing.item_id,
                            "media_content_type": new_playing.media_type.value
                            if new_playing.media_type
                            else None,
                            "media_title": new_playing.name,
                        },
                    )

                # Check pause state
                old_paused = old_session.play_state.is_paused if old_session.play_state else False
                new_paused = session.play_state.is_paused if session.play_state else False
                if old_paused != new_paused:
                    if new_paused:
                        self._fire_event(device_id, "playback_paused")
                    else:
                        self._fire_event(device_id, "playback_resumed")

        # Update previous sessions tracking
        self._previous_sessions = current_devices

    def _fire_event(
        self,
        device_id: str,
        event_type: str,
        extra_data: dict[str, str | None] | None = None,
    ) -> None:
        """Fire an Emby event for automations.

        Args:
            device_id: The device ID the event is for.
            event_type: Type of event (playback_started, etc).
            extra_data: Optional extra data to include in the event.
        """
        entity_id = self._get_entity_id_for_device(device_id)
        if not entity_id:
            _LOGGER.debug(
                "Cannot fire event %s for device %s - no entity found",
                event_type,
                device_id,
            )
            return

        data: dict[str, str | None] = {
            CONF_ENTITY_ID: entity_id,
            CONF_TYPE: event_type,
        }
        if extra_data:
            data.update(extra_data)

        self.hass.bus.async_fire(f"{DOMAIN}_event", data)
        _LOGGER.debug("Fired %s event for %s", event_type, entity_id)

    def _get_entity_id_for_device(self, device_id: str) -> str | None:
        """Get entity ID for a device ID.

        Args:
            device_id: The device ID to look up.

        Returns:
            Entity ID if found, None otherwise.
        """
        entity_registry = er.async_get(self.hass)

        # The unique_id of our media_player entities is {server_id}_{device_id}
        unique_id = f"{self.server_id}_{device_id}"
        entity_id: str | None = entity_registry.async_get_entity_id(
            "media_player", DOMAIN, unique_id
        )
        return entity_id

    # =========================================================================
    # Phase 21: WebSocket Event Handlers
    # =========================================================================

    def _handle_library_changed(self, data: object) -> None:
        """Handle LibraryChanged WebSocket message.

        Fired when items are added, updated, or removed from libraries.
        Clears browse cache and triggers coordinator refresh.

        Args:
            data: Message data from WebSocket.
        """
        if not isinstance(data, dict):
            return

        library_data: EmbyLibraryChangedData = data  # type: ignore[assignment]

        # Fire Home Assistant event (documented external automation event: one per frame)
        self.hass.bus.async_fire(
            "embymedia_library_updated",
            {
                "server_id": self.server_id,
                "server_name": self.server_name,
                "items_added": library_data.get("ItemsAdded", []),
                "items_updated": library_data.get("ItemsUpdated", []),
                "items_removed": library_data.get("ItemsRemoved", []),
                "folders_added_to": library_data.get("FoldersAddedTo", []),
                "folders_removed_from": library_data.get("FoldersRemovedFrom", []),
            },
        )

        _LOGGER.debug(
            "Library changed on %s: %d added, %d updated, %d removed",
            self.server_name,
            len(library_data.get("ItemsAdded", [])),
            len(library_data.get("ItemsUpdated", [])),
            len(library_data.get("ItemsRemoved", [])),
        )

        # Internal maintenance (browse cache, discovery invalidation, library refresh)
        # is coalesced into one entry-owned flush per burst (Issue #364).
        self._mark_library_dirty()

    def _mark_library_dirty(self) -> None:
        """Mark library maintenance dirty and arm at most one flush (Issue #364).

        A burst of frames sets one flag and at most one timer; it never schedules a
        task per frame. The flush runs LIBRARY_FLUSH_MAX_LATENCY_SECONDS after the
        first dirty mark of the window, so every change in the window is published
        by that flush.
        """
        self._library_dirty_all = True
        if self._library_flush_unsub is None:
            self._library_flush_unsub = async_call_later(
                self.hass, LIBRARY_FLUSH_MAX_LATENCY_SECONDS, self._fire_library_flush
            )

    @callback
    def _fire_library_flush(self, _now: datetime) -> None:
        """Run the entry's pending library flush (timer callback)."""
        self._library_flush_unsub = None
        if not self._library_dirty_all:
            return
        if self._library_refresh_task is not None and not self._library_refresh_task.done():
            # A refresh is still in flight. Keep the dirty flag and do no work now: the
            # refresh's completion arms exactly one follow-up flush, which publishes
            # the changes once. Nothing is dropped and nothing runs twice.
            return
        self._library_dirty_all = False
        self.client.clear_browse_cache()
        self._invalidate_all_discovery_caches()
        self._library_refresh_task = self.hass.async_create_task(self._run_library_refresh())

    async def _run_library_refresh(self) -> None:
        """Refresh the library coordinator, then re-arm one follow-up if dirtied meanwhile."""
        runtime_data = getattr(self.config_entry, "runtime_data", None)
        library = getattr(runtime_data, "library_coordinator", None)
        try:
            if library is not None:
                await library.async_request_refresh()
        finally:
            self._library_refresh_task = None
            if self._library_dirty_all and self._library_flush_unsub is None:
                self._mark_library_dirty()

    def _handle_user_data_changed(self, data: object) -> None:
        """Handle UserDataChanged WebSocket message.

        Fired when user-specific item data changes (favorites, played, ratings).

        Documented payload (Web-Socket.html): Data = {"UserId": <user>, "UserDataList": [...]}
        where the list items carry no UserId. Legacy payloads nest UserId on each item;
        an item's own UserId takes precedence over the envelope. Malformed payloads are
        logged and ignored so the socket stays connected.

        Args:
            data: Message data from WebSocket.
        """
        if not isinstance(data, dict):
            _LOGGER.debug("Ignoring malformed UserDataChanged payload on %s", self.server_name)
            return

        envelope_user_id = _non_empty_str(data.get("UserId"))
        user_data_list = data.get("UserDataList")
        if not isinstance(user_data_list, list):
            _LOGGER.debug("Ignoring UserDataChanged without UserDataList on %s", self.server_name)
            return

        affected_users: set[str] = set()
        for item_data in user_data_list:
            if not isinstance(item_data, dict):
                continue

            item_id = _non_empty_str(item_data.get("ItemId"))
            user_id = _non_empty_str(item_data.get("UserId")) or envelope_user_id

            if item_id is None or user_id is None:
                continue

            affected_users.add(user_id)

            # Fire Home Assistant event for each changed item
            self.hass.bus.async_fire(
                "embymedia_user_data_changed",
                {
                    "server_id": self.server_id,
                    "server_name": self.server_name,
                    "user_id": user_id,
                    "item_id": item_id,
                    "is_favorite": item_data.get("IsFavorite"),
                    "played": item_data.get("Played"),
                    "playback_position_ticks": item_data.get("PlaybackPositionTicks"),
                    "play_count": item_data.get("PlayCount"),
                    "rating": item_data.get("Rating"),
                    "last_played_date": item_data.get("LastPlayedDate"),
                },
            )

        _LOGGER.debug(
            "User data changed on %s: %d users affected, %d items listed",
            self.server_name,
            len(affected_users),
            len(user_data_list),
        )

        # Invalidate discovery cache only for the users whose data actually changed
        for user_id in sorted(affected_users):
            self._invalidate_discovery_cache_for_user(user_id)

    def _handle_notification_added(self, data: object) -> None:
        """Handle NotificationAdded WebSocket message.

        Fired when a server notification is created.
        Forwards the notification to Home Assistant.

        Args:
            data: Message data from WebSocket.
        """
        if not isinstance(data, dict):
            return

        notification: EmbyNotificationData = data  # type: ignore[assignment]
        name = notification.get("Name", "")
        description = notification.get("Description")
        level = notification.get("Level", "Normal")

        # Fire Home Assistant event
        self.hass.bus.async_fire(
            "embymedia_notification",
            {
                "server_id": self.server_id,
                "server_name": self.server_name,
                "name": name,
                "description": description,
                "level": level,
                "notification_type": notification.get("NotificationType", "Info"),
                "url": notification.get("Url"),
                "date": notification.get("Date"),
            },
        )

        _LOGGER.info(
            "Notification from %s [%s]: %s - %s",
            self.server_name,
            level,
            name,
            description,
        )

    def _handle_user_changed(self, message_type: str, data: object) -> None:
        """Handle UserUpdated/UserDeleted WebSocket message.

        Fired when user accounts are modified or deleted.

        UserDeleted documented Data = the user id string; the legacy shape
        {"UserId": ...} is still accepted. Malformed payloads are logged and ignored.

        Args:
            message_type: "UserUpdated" or "UserDeleted"
            data: Message data from WebSocket.
        """
        user_name: str | None = None
        if message_type == "UserDeleted":
            user_id = _parse_deleted_user_id(data)
        else:
            if not isinstance(data, dict):
                return
            user_data: EmbyUserChangedData = data  # type: ignore[assignment]
            user_id = _non_empty_str(user_data.get("UserId"))
            user_name = user_data.get("UserName")

        if user_id is None:
            _LOGGER.debug("Ignoring malformed %s payload on %s", message_type, self.server_name)
            return

        # Fire Home Assistant event
        self.hass.bus.async_fire(
            "embymedia_user_changed",
            {
                "server_id": self.server_id,
                "server_name": self.server_name,
                "user_id": user_id,
                "user_name": user_name,
                "change_type": "deleted" if message_type == "UserDeleted" else "updated",
            },
        )

        _LOGGER.info(
            "User %s on %s: %s",
            user_id,
            self.server_name,
            "deleted" if message_type == "UserDeleted" else "updated",
        )

        if message_type == "UserDeleted":
            self._drop_discovery_coordinator_for_user(user_id)

    def _drop_discovery_coordinator_for_user(self, user_id: str) -> None:
        """Remove and shut down the discovery coordinator of a deleted user (#394).

        Removing the entry stops any rebuild of its cache. The coordinator's cache
        is cleared and its scheduled refresh is shut down. Other users are untouched.

        Args:
            user_id: The deleted user's id.
        """
        discovery_coordinators = getattr(
            getattr(self.config_entry, "runtime_data", None),
            "discovery_coordinators",
            None,
        )
        if not discovery_coordinators:
            return

        coordinator = discovery_coordinators.pop(user_id, None)
        if coordinator is None:
            return

        coordinator.invalidate_cache_for_user(user_id)
        self.hass.async_create_task(coordinator.async_shutdown())
        _LOGGER.debug(
            "Dropped discovery coordinator for deleted user %s on %s",
            user_id,
            self.server_name,
        )


def _is_stale(record: dict[str, int | str | float], now: float, max_age_seconds: float) -> bool:
    """Return True when a playback record is past its monotonic freshness window.

    Issue #373: a record with no usable freshness value (missing, non-numeric,
    or non-finite) is stale regardless of host uptime. It must never be treated
    as fresh because the monotonic clock happens to be small.

    Args:
        record: One tracked playback record.
        now: Current monotonic time in seconds.
        max_age_seconds: Freshness window in seconds.

    Returns:
        True when the record should be reaped by age.
    """
    last_seen = record.get("last_seen")
    if isinstance(last_seen, bool) or not isinstance(last_seen, (int, float)):
        return True
    if not math.isfinite(last_seen):
        return True
    return now - last_seen > max_age_seconds


def _active_device_ids(sessions_data: list[EmbySessionResponse]) -> set[str]:
    """Return device IDs the authoritative snapshot lists as playing (Issue #373).

    Read from the raw frame, not the parsed session, so a frame that fails to
    parse cannot drop a still-playing device and reap its live record.

    Args:
        sessions_data: Raw Sessions frames from the server.

    Returns:
        Device IDs whose frame carries a NowPlayingItem.
    """
    active: set[str] = set()
    for frame in sessions_data:
        device_id = frame.get("DeviceId")
        if device_id and frame.get("NowPlayingItem"):
            active.add(str(device_id))
    return active


def _non_empty_str(value: object) -> str | None:
    """Return the stripped value if it is a non-blank string, otherwise None."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _parse_deleted_user_id(data: object) -> str | None:
    """Extract the user id from a UserDeleted payload.

    Documented: the bare user id string. Legacy: {"UserId": "..."}.
    """
    if isinstance(data, dict):
        return _non_empty_str(data.get("UserId"))
    return _non_empty_str(data)


__all__ = ["EmbyDataUpdateCoordinator"]
