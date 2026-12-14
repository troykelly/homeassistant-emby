"""Issue #373: bound playback bookkeeping after missed stop frames.

Acceptance:
1. A 1,000-session replay (progress, then SessionEnded per device, no
   PlaybackStopped) returns retained state to a bounded baseline, including
   overlapping device IDs and a missed stop during reconnect.
2. Active or paused sessions present in the authoritative snapshot are not
   reaped or double-counted; unload releases remaining records and timers.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

EMBY_TICKS_PER_SECOND = 10_000_000


class _FakeClock:
    """Deterministic monotonic clock injected into the coordinator."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _frame(
    device_id: str,
    *,
    playing: bool = False,
    paused: bool = False,
    seconds: int = 0,
) -> dict[str, Any]:
    """Build a raw Sessions entry for one remote-controllable device.

    A live snapshot reports the current playback position, so ``seconds`` is
    the position a real Sessions frame would carry.
    """
    frame: dict[str, Any] = {
        "Id": f"sess-{device_id}",
        "DeviceId": device_id,
        "DeviceName": device_id,
        "Client": "Emby Theater",
        "SupportsRemoteControl": True,
        "UserId": "user-1",
        "UserName": "alice",
        "SupportedCommands": ["SetVolume"],
    }
    if playing:
        frame["NowPlayingItem"] = {"Id": "item-1", "Name": "Movie", "Type": "Movie"}
        frame["PlayState"] = {"PositionTicks": seconds * EMBY_TICKS_PER_SECOND, "IsPaused": paused}
    return frame


def _progress(
    device_id: str, play_session_id: str, seconds: int, *, paused: bool = False
) -> dict[str, Any]:
    """Build a PlaybackProgress payload."""
    ticks = seconds * EMBY_TICKS_PER_SECOND
    return {
        "UserId": "user-1",
        "UserName": "alice",
        "PlaySessionId": play_session_id,
        "DeviceId": device_id,
        "ItemId": "item-1",
        "ItemName": "Movie",
        "PositionTicks": ticks,
        "PlayState": {"PositionTicks": ticks, "IsPaused": paused},
    }


@pytest.fixture
def clock() -> _FakeClock:
    """Return a deterministic monotonic clock."""
    return _FakeClock()


@pytest.fixture
def coord(
    hass: HomeAssistant,
    mock_emby_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    clock: _FakeClock,
) -> EmbyDataUpdateCoordinator:
    """Return a coordinator with an injected monotonic clock."""
    from custom_components.embymedia.coordinator import EmbyDataUpdateCoordinator

    mock_emby_client.async_get_sessions = AsyncMock(return_value=[])
    mock_config_entry.add_to_hass(hass)
    coordinator = EmbyDataUpdateCoordinator(
        hass=hass,
        client=mock_emby_client,
        server_id="server-373",
        server_name="Test Server",
        config_entry=mock_config_entry,
    )
    coordinator._monotonic = clock
    return coordinator


class TestIssue493CapturedPausedSessions:
    """A reduced paused frame updates bookkeeping; an idle frame clears it."""

    async def test_captured_pause_frame_keeps_then_idle_snapshot_removes_bookkeeping(
        self, coord: EmbyDataUpdateCoordinator
    ) -> None:
        """An authentic paused-frame shape retains one record until playback ends."""
        fixture_path = Path(__file__).parent / "fixtures/issue_493_sessions_paused_frame.json"
        envelope = json.loads(fixture_path.read_text(encoding="utf-8"))
        assert isinstance(envelope, dict)
        assert envelope["MessageType"] == "Sessions"
        sessions = envelope["Data"]
        assert isinstance(sessions, list)
        assert len(sessions) == 1
        frame = sessions[0]
        assert isinstance(frame, dict)
        assert frame["PlayState"]["IsPaused"] is True
        assert frame["PlayState"]["PositionTicks"] == 1_200_000_000

        # Seed only 10 seconds below the synthetic paused position: that delta
        # is below MAX_PLAYBACK_DELTA_SECONDS, so an absent paused guard counts it.
        device_id = frame["DeviceId"]
        user_id = frame["UserId"]
        play_session_id = "synthetic-play-493"
        coord._track_playback_progress(
            {
                "UserId": user_id,
                "PlaySessionId": play_session_id,
                "DeviceId": device_id,
                "ItemId": frame["NowPlayingItem"]["Id"],
                "PositionTicks": 1_100_000_000,
                "PlayState": {"PositionTicks": 1_100_000_000, "IsPaused": False},
            }
        )
        before_watch_time = coord.daily_watch_time

        coord._handle_websocket_message(envelope["MessageType"], sessions)

        expected_key = f"{user_id}:{play_session_id}"
        assert list(coord._playback_sessions) == [expected_key]
        assert coord._device_index == {device_id: {expected_key}}
        assert (
            coord._playback_sessions[expected_key]["position_ticks"]
            == frame["PlayState"]["PositionTicks"]
        )
        assert coord.daily_watch_time == before_watch_time

        coord._handle_websocket_message(envelope["MessageType"], sessions)
        assert list(coord._playback_sessions) == [expected_key]
        assert coord._device_index == {device_id: {expected_key}}
        assert coord.daily_watch_time == before_watch_time

        from custom_components.embymedia.coordinator import DEFAULT_STALE_SESSION_MAX_AGE

        coord._monotonic.now += 2 * DEFAULT_STALE_SESSION_MAX_AGE
        coord._process_sessions_data(sessions)
        coord._cleanup_stale_sessions()
        assert list(coord._playback_sessions) == [expected_key]
        assert coord._device_index == {device_id: {expected_key}}

        idle_frame = dict(frame)
        idle_frame.pop("NowPlayingItem")
        idle_frame.pop("PlayState")
        coord._handle_websocket_message("Sessions", [idle_frame])

        assert coord._playback_sessions == {}
        assert coord._device_index == {}


class TestReplayReturnsToBaseline:
    """Acceptance 1: the 1,000-session replay is bounded."""

    async def test_thousand_sessions_one_device_return_to_baseline(
        self, coord: EmbyDataUpdateCoordinator
    ) -> None:
        """1,000 progress+SessionEnded cycles on one device leave zero records."""
        peak = 0
        for i in range(1000):
            coord._track_playback_progress(_progress("device-1", f"play-{i}", 10))
            coord._handle_websocket_message("SessionEnded", {"DeviceId": "device-1"})
            peak = max(peak, len(coord._playback_sessions))

        # Baseline: nothing retained. Before the fix all 1,000 records remain.
        assert len(coord._playback_sessions) == 0
        assert peak <= 1

    async def test_overlapping_device_ids_do_not_cross_retire(
        self, coord: EmbyDataUpdateCoordinator
    ) -> None:
        """SessionEnded for device-1 must not remove device-10 (prefix overlap).

        The authoritative snapshot still lists device-10 as playing, so the
        REST refresh that follows SessionEnded must keep its record.
        """
        coord.client.async_get_sessions = AsyncMock(
            return_value=[_frame("device-10", playing=True)]
        )
        coord._track_playback_progress(_progress("device-10", "play-device-10", 5))
        coord._track_playback_progress(_progress("device-1", "play-a", 5))

        coord._cleanup_session_tracking({"DeviceId": "device-1"})
        coord._process_sessions_data([_frame("device-10", playing=True)])

        assert "user-1:play-a" not in coord._playback_sessions
        assert "user-1:play-device-10" in coord._playback_sessions

    async def test_missed_stop_during_reconnect_is_reaped_by_snapshot(
        self, coord: EmbyDataUpdateCoordinator
    ) -> None:
        """Sessions snapshot after reconnect that lists no playback retires the record."""
        for i in range(1000):
            coord._track_playback_progress(_progress("device-1", f"play-{i}", 10))
        # Reconnect: the authoritative snapshot shows device-1 idle.
        coord._process_sessions_data([_frame("device-1")])

        assert len(coord._playback_sessions) == 0


class TestAuthoritativeSnapshotReaping:
    """Records are retired when the snapshot no longer shows playback for the device."""

    async def test_snapshot_without_playback_retires_record(
        self, coord: EmbyDataUpdateCoordinator
    ) -> None:
        """A device listed idle in the snapshot loses its tracked records."""
        coord._track_playback_progress(_progress("device-1", "play-1", 10))

        coord._process_sessions_data([_frame("device-1")])

        assert len(coord._playback_sessions) == 0

    async def test_snapshot_with_active_session_keeps_record(
        self, coord: EmbyDataUpdateCoordinator
    ) -> None:
        """An active session still present in the snapshot is kept."""
        coord._track_playback_progress(_progress("device-1", "play-1", 10))

        coord._process_sessions_data([_frame("device-1", playing=True)])

        assert "user-1:play-1" in coord._playback_sessions


class TestActiveAndPausedSessions:
    """Acceptance 2: active or paused sessions are not reaped or double-counted."""

    async def test_active_session_survives_past_stale_window(
        self, coord: EmbyDataUpdateCoordinator, clock: _FakeClock
    ) -> None:
        """A session the snapshot keeps listing is not reaped by the stale window."""
        from custom_components.embymedia.coordinator import DEFAULT_STALE_SESSION_MAX_AGE

        coord._track_playback_progress(_progress("device-1", "play-1", 10))
        playing = [_frame("device-1", playing=True)]
        coord._process_sessions_data(playing)

        clock.now += 2 * DEFAULT_STALE_SESSION_MAX_AGE
        coord._process_sessions_data(playing)

        assert "user-1:play-1" in coord._playback_sessions

    async def test_paused_session_is_not_double_counted(
        self, coord: EmbyDataUpdateCoordinator
    ) -> None:
        """Play 0-10s, pause, resume to 30s: 20s counted once, not 30s or 40s."""
        coord._track_playback_progress(_progress("device-1", "play-1", 0))
        coord._track_playback_progress(_progress("device-1", "play-1", 10))
        coord._track_playback_progress(_progress("device-1", "play-1", 20, paused=True))
        coord._process_sessions_data([_frame("device-1", playing=True, paused=True, seconds=20)])
        coord._track_playback_progress(_progress("device-1", "play-1", 30))

        assert len(coord._playback_sessions) == 1
        assert coord.daily_watch_time == 20

    async def test_snapshot_position_does_not_double_count_progress(
        self, coord: EmbyDataUpdateCoordinator
    ) -> None:
        """Snapshot and progress share one record, so forward movement counts once."""
        coord._track_playback_progress(_progress("device-1", "play-1", 10))
        coord._process_sessions_data([_frame("device-1", playing=True, seconds=10)])
        coord._track_playback_progress(_progress("device-1", "play-1", 20))

        assert len(coord._playback_sessions) == 1
        assert coord.daily_watch_time == 10


class TestMonotonicStaleWindow:
    """Stale retention uses the monotonic clock and is documented as a window."""

    async def test_unlisted_record_past_window_is_reaped_by_sweep(
        self, coord: EmbyDataUpdateCoordinator, clock: _FakeClock
    ) -> None:
        """A record with no device ID, not refreshed past the window, is reaped."""
        from custom_components.embymedia.coordinator import DEFAULT_STALE_SESSION_MAX_AGE

        coord._playback_sessions["user-1:orphan"] = {"position_ticks": 1, "last_seen": clock.now}
        clock.now += DEFAULT_STALE_SESSION_MAX_AGE + 1

        coord._process_sessions_data([])

        assert "user-1:orphan" not in coord._playback_sessions


class TestUnloadReleasesState:
    """Acceptance 2: unload leaves zero records and no pending timers."""

    async def test_shutdown_releases_records_and_timers(
        self, coord: EmbyDataUpdateCoordinator
    ) -> None:
        """After shutdown no records, device index entries or timers remain."""
        coord._track_playback_progress(_progress("device-1", "play-1", 10))
        coord._track_playback_progress(_progress("device-2", "play-2", 10))
        debounce_unsub = MagicMock()
        library_unsub = MagicMock()
        coord._debounce_unsub = debounce_unsub
        coord._library_flush_unsub = library_unsub

        await coord.async_shutdown_websocket()

        assert coord._playback_sessions == {}
        assert coord._device_index == {}
        debounce_unsub.assert_called_once()
        library_unsub.assert_called_once()
        assert coord._debounce_unsub is None
        assert coord._library_flush_unsub is None


class TestSnapshotParseFailureDoesNotReap:
    """An active device still present in the snapshot is never reaped by a parse error."""

    async def test_playing_device_with_unparseable_frame_keeps_record(
        self, coord: EmbyDataUpdateCoordinator
    ) -> None:
        """A playing frame missing a required field still proves the device is active."""
        coord._track_playback_progress(_progress("device-1", "play-1", 10))
        # Missing required "Client" key: parse_session raises KeyError, but the
        # frame still lists device-1 with NowPlayingItem, so it is not stopped.
        broken = _frame("device-1", playing=True, seconds=10)
        del broken["Client"]

        coord._process_sessions_data([broken])

        assert "user-1:play-1" in coord._playback_sessions


class TestPollPathDoesNotStaleReapListedPlayback:
    """Blocker 1: the REST poll path must not reap a device the snapshot lists as playing."""

    async def test_polled_playing_device_retained_past_window(
        self,
        coord: EmbyDataUpdateCoordinator,
        clock: _FakeClock,
    ) -> None:
        """Film longer than the window, WebSocket down: only polling frames arrive."""
        from custom_components.embymedia.coordinator import STALE_PLAYBACK_WINDOW_SECONDS

        coord._track_playback_progress(_progress("device-1", "play-1", 10))
        playing_poll = [_frame("device-1", playing=True, seconds=10)]
        coord.client.async_get_sessions = AsyncMock(return_value=playing_poll)

        # Advance past the window with polling only (no PlaybackProgress frames).
        clock.now += STALE_PLAYBACK_WINDOW_SECONDS + 60
        await coord._async_update_data()

        assert "user-1:play-1" in coord._playback_sessions


class TestSnapshotFirstOrdering:
    """Blocker 2: a snapshot that precedes progress must not double-count one play."""

    async def test_snapshot_first_yields_one_record_and_no_double_count(
        self, coord: EmbyDataUpdateCoordinator
    ) -> None:
        """Snapshot arrives before the first progress frame for the same play."""
        # Snapshot first: no record yet, creates the device-keyed record at 0s.
        coord._process_sessions_data([_frame("device-1", playing=True, seconds=0)])
        # Progress carries the real PlaySessionId and advances 0 -> 10s.
        coord._track_playback_progress(_progress("device-1", "play-1", 10))
        # Next snapshot reports 10s; must reuse the one record.
        coord._process_sessions_data([_frame("device-1", playing=True, seconds=10)])
        # Progress advances 10 -> 20s.
        coord._track_playback_progress(_progress("device-1", "play-1", 20))

        assert len(coord._playback_sessions) == 1
        assert coord.daily_watch_time == 20


class TestDeviceIndexPopulatedByRealPath:
    """Index is populated by the real track path, not seeded by hand."""

    async def test_track_populates_device_index(self, coord: EmbyDataUpdateCoordinator) -> None:
        """Tracking a progress frame indexes its record under its DeviceId."""
        coord._track_playback_progress(_progress("device-1", "play-1", 5))

        assert coord._device_index == {"device-1": {"user-1:play-1"}}
        coord._cleanup_session_tracking({"DeviceId": "device-1"})
        assert coord._playback_sessions == {}
        assert coord._device_index == {}


class TestSnapshotFirstSingleRecordAndCount:
    """Blocker 2 evidence: exact record key and exact movement count."""

    async def test_snapshot_first_single_key_and_exact_count(
        self, coord: EmbyDataUpdateCoordinator
    ) -> None:
        """One play keeps one key, the PlaySessionId key, and 20s total movement."""
        coord._process_sessions_data([_frame("device-1", playing=True, seconds=0)])
        coord._track_playback_progress(_progress("device-1", "play-1", 10))
        coord._process_sessions_data([_frame("device-1", playing=True, seconds=10)])
        coord._track_playback_progress(_progress("device-1", "play-1", 20))

        assert list(coord._playback_sessions) == ["user-1:play-1"]
        assert coord._device_index == {"device-1": {"user-1:play-1"}}
        assert coord.daily_watch_time == 20


class TestDefensiveGuards:
    """Guards in the snapshot-reuse and migration helpers are exercised."""

    async def test_frame_without_device_id_keeps_its_own_key(
        self, coord: EmbyDataUpdateCoordinator
    ) -> None:
        """A snapshot frame with no DeviceId is keyed by its own fallback, not a device."""
        frame = {
            "UserId": "user-1",
            "UserName": "alice",
            "NowPlayingItem": {"Id": "item-1", "Name": "M", "Type": "Movie"},
            "PlayState": {"PositionTicks": 0, "IsPaused": False},
            "Id": "sess-x",
        }
        coord._track_playback_progress(frame)

        # No device means no device index entry, and the record is still tracked.
        assert coord._device_index == {}
        assert len(coord._playback_sessions) == 1

    async def test_migrate_missing_snapshot_record_is_noop(
        self, coord: EmbyDataUpdateCoordinator
    ) -> None:
        """Migrating a snapshot record that is already gone changes nothing."""
        coord._track_playback_progress(_progress("device-1", "play-1", 5))
        before = dict(coord._playback_sessions)

        coord._migrate_playback_record("user-1:missing-key", "user-1:play-9")

        assert coord._playback_sessions == before


class TestMissingFreshnessIsStaleAnyUptime:
    """A record with no usable freshness is reaped regardless of host monotonic uptime."""

    async def test_record_without_last_seen_reaped_on_low_uptime_clock(
        self, coord: EmbyDataUpdateCoordinator, clock: _FakeClock
    ) -> None:
        """Clock below the window (fresh boot / CI runner) must not keep a stamp-less record."""
        clock.now = 100.0  # well under the 3600 s window
        coord._playback_sessions["user-abc:session-no-timestamp"] = {
            "position_ticks": 100,
        }

        coord._cleanup_stale_sessions()

        assert "user-abc:session-no-timestamp" not in coord._playback_sessions

    async def test_record_with_non_numeric_last_seen_reaped_on_low_uptime_clock(
        self, coord: EmbyDataUpdateCoordinator, clock: _FakeClock
    ) -> None:
        """A malformed freshness value is treated as stale, not as fresh-at-epoch."""
        clock.now = 100.0
        coord._playback_sessions["user-abc:session-invalid"] = {
            "position_ticks": 100,
            "last_seen": "not-a-number",
        }

        coord._cleanup_stale_sessions()

        assert "user-abc:session-invalid" not in coord._playback_sessions


class TestNonFiniteFreshnessIsStale:
    """A NaN or infinite freshness value is stale, never a fresh record."""

    async def test_nan_last_seen_is_reaped(
        self, coord: EmbyDataUpdateCoordinator, clock: _FakeClock
    ) -> None:
        """NaN comparisons are always False, so NaN must be handled explicitly."""
        clock.now = 100.0
        coord._playback_sessions["user-abc:session-nan"] = {
            "position_ticks": 100,
            "last_seen": float("nan"),
        }

        coord._cleanup_stale_sessions()

        assert "user-abc:session-nan" not in coord._playback_sessions
